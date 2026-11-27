#include "modules.h"
#include <gum/gumandroid.h>
#include <gum/gummoduleregistry.h>
#include <json-glib/json-glib.h>
#include <dlfcn.h>
#include <string.h>

typedef struct { gchar *id; GumModule *module; } Instance;
typedef struct {
    guint id;
    gchar *instance;
    GumModule *module;
    gpointer pin;
} BoundModule;
struct _EngineModules { GHashTable *bindings; guint next; };
typedef struct { const gchar *name; gchar *matched_name; GumAddress address; } ExportSearch;
typedef struct { GumAddress address; gboolean executable; } RangeSearch;

static GMutex registry_mutex;
static GHashTable *by_id;
static GHashTable *by_base;
static guint64 next_instance;
static gsize registry_ready;
static GumAndroidUnrestrictedLinkerApi linker_api;
static gboolean have_linker_api;
static gint registry_revision;

static gchar *to_json(JsonBuilder *builder) {
    JsonNode *node = json_builder_get_root(builder);
    JsonGenerator *generator = json_generator_new();
    json_generator_set_root(generator, node);
    gchar *text = json_generator_to_data(generator, NULL);
    json_node_free(node);
    g_object_unref(generator);
    g_object_unref(builder);
    return text;
}

static void address_member(JsonBuilder *builder, const gchar *name, GumAddress address) {
    gchar *text = g_strdup_printf("0x%" G_GINT64_MODIFIER "x", (guint64) address);
    json_builder_set_member_name(builder, name);
    json_builder_add_string_value(builder, text);
    g_free(text);
}

static void describe(JsonBuilder *builder, const gchar *id, GumModule *module) {
    const GumMemoryRange *range = gum_module_get_range(module);
    json_builder_set_member_name(builder, "instance_id");
    json_builder_add_string_value(builder, id);
    json_builder_set_member_name(builder, "name");
    json_builder_add_string_value(builder, gum_module_get_name(module));
    json_builder_set_member_name(builder, "path");
    json_builder_add_string_value(builder, gum_module_get_path(module));
    address_member(builder, "base", range->base_address);
    json_builder_set_member_name(builder, "size");
    json_builder_add_int_value(builder, (gint64) range->size);
}

static void added(GumModuleRegistry *registry, GumModule *module, gpointer unused) {
    (void) registry; (void) unused;
    g_atomic_int_inc(&registry_revision);
    gpointer base = GSIZE_TO_POINTER(gum_module_get_range(module)->base_address);
    g_mutex_lock(&registry_mutex);
    if (!g_hash_table_contains(by_base, base)) {
        Instance *entry = g_new0(Instance, 1);
        entry->id = g_strdup_printf("instance-%" G_GUINT64_FORMAT, ++next_instance);
        entry->module = g_object_ref(module);
        g_hash_table_insert(by_base, base, entry);
        g_hash_table_insert(by_id, entry->id, entry);
    }
    g_mutex_unlock(&registry_mutex);
}

static gboolean seed(GumModule *module, gpointer registry) {
    added(registry, module, NULL);
    return TRUE;
}

static void removed(GumModuleRegistry *registry, GumModule *module, gpointer unused) {
    (void) registry; (void) unused;
    g_atomic_int_inc(&registry_revision);
    gpointer base = GSIZE_TO_POINTER(gum_module_get_range(module)->base_address);
    Instance *dead = NULL;
    g_mutex_lock(&registry_mutex);
    Instance *entry = g_hash_table_lookup(by_base, base);
    if (entry != NULL && entry->module == module) {
        g_hash_table_steal(by_base, base);
        g_hash_table_steal(by_id, entry->id);
        dead = entry;
    }
    g_mutex_unlock(&registry_mutex);
    if (dead != NULL) {
        g_object_unref(dead->module);
        g_free(dead->id);
        g_free(dead);
    }
}

static void free_instance(gpointer data) {
    Instance *entry = data;
    g_object_unref(entry->module);
    g_free(entry->id);
    g_free(entry);
}

static gboolean snapshot_module(GumModule *module, gpointer data) {
    g_ptr_array_add(data, g_object_ref(module));
    return TRUE;
}

static gboolean refresh_live(void) {
    /* Android's rtld notification may run before the final unlink. Reconcile
     * against Gum's direct, linker-locked enumeration, not its event cache. */
    for (guint attempt = 0; attempt != 8; ++attempt) {
        gint revision = g_atomic_int_get(&registry_revision);
        GPtrArray *snapshot = g_ptr_array_new_with_free_func(g_object_unref);
        gum_android_enumerate_modules(snapshot_module, snapshot);
        GPtrArray *dead = g_ptr_array_new_with_free_func(free_instance);
        GHashTable *seen = g_hash_table_new(g_direct_hash, g_direct_equal);
        g_mutex_lock(&registry_mutex);
        if (revision != g_atomic_int_get(&registry_revision)) {
            g_mutex_unlock(&registry_mutex);
            g_ptr_array_unref(snapshot); g_ptr_array_unref(dead); g_hash_table_unref(seen);
            continue;
        }
        for (guint i = 0; i != snapshot->len; ++i) {
            GumModule *module = g_ptr_array_index(snapshot, i);
            const GumMemoryRange *range = gum_module_get_range(module);
            gpointer base = GSIZE_TO_POINTER(range->base_address);
            Instance *entry = g_hash_table_lookup(by_base, base);
            if (entry != NULL && (strcmp(gum_module_get_path(entry->module), gum_module_get_path(module)) != 0 ||
                gum_module_get_range(entry->module)->size != range->size)) {
                g_hash_table_steal(by_id, entry->id);
                g_hash_table_steal(by_base, base);
                g_ptr_array_add(dead, entry);
                entry = NULL;
            }
            if (entry == NULL) {
                entry = g_new0(Instance, 1);
                entry->id = g_strdup_printf("instance-%" G_GUINT64_FORMAT, ++next_instance);
                entry->module = g_object_ref(module);
                g_hash_table_insert(by_base, base, entry);
                g_hash_table_insert(by_id, entry->id, entry);
            }
            g_hash_table_add(seen, base);
        }
        GHashTableIter iterator; gpointer base, value;
        g_hash_table_iter_init(&iterator, by_base);
        while (g_hash_table_iter_next(&iterator, &base, &value)) {
            if (!g_hash_table_contains(seen, base)) {
                Instance *entry = value;
                g_hash_table_steal(by_id, entry->id);
                g_hash_table_iter_steal(&iterator);
                g_ptr_array_add(dead, entry);
            }
        }
        g_mutex_unlock(&registry_mutex);
        g_ptr_array_unref(snapshot); g_ptr_array_unref(dead); g_hash_table_unref(seen);
        return TRUE;
    }
    return FALSE;
}

static void ensure_registry(void) {
    /* Called only after gum_init_embedded(). */
    if (g_once_init_enter(&registry_ready)) {
        by_id = g_hash_table_new(g_str_hash, g_str_equal);
        by_base = g_hash_table_new(g_direct_hash, g_direct_equal);
        have_linker_api = gum_android_find_unrestricted_linker_api(&linker_api);
        GumModuleRegistry *registry = gum_module_registry_obtain();
        gum_module_registry_lock(registry);
        g_signal_connect(registry, "module-added", G_CALLBACK(added), NULL);
        g_signal_connect(registry, "module-removed", G_CALLBACK(removed), NULL);
        gum_module_registry_enumerate_modules(registry, seed, registry);
        gum_module_registry_unlock(registry);
        g_once_init_leave(&registry_ready, 1);
    }
}

static void free_binding(gpointer data) {
    BoundModule *binding = data;
    if (binding->pin != NULL) dlclose(binding->pin);
    g_object_unref(binding->module);
    g_free(binding->instance);
    g_free(binding);
}

EngineModules *engine_modules_new(void) {
    ensure_registry();
    EngineModules *self = g_new0(EngineModules, 1);
    self->bindings = g_hash_table_new_full(g_direct_hash, g_direct_equal, NULL, free_binding);
    return self;
}

void engine_modules_free(EngineModules *self) {
    g_hash_table_unref(self->bindings);
    g_free(self);
}

static gint compare_instances(gconstpointer left, gconstpointer right) {
    const Instance *a = *(Instance *const *) left, *b = *(Instance *const *) right;
    GumAddress x = gum_module_get_range(a->module)->base_address;
    GumAddress y = gum_module_get_range(b->module)->base_address;
    return x < y ? -1 : x > y;
}

gchar *engine_modules_list(EngineModules *self, const gchar *name, guint offset, guint limit, gchar **error) {
    (void) self;
    if (!refresh_live()) { *error = g_strdup("MODULE_BUSY: module map changed during enumeration"); return NULL; }
    JsonBuilder *builder = json_builder_new();
    json_builder_begin_object(builder);
    json_builder_set_member_name(builder, "instances");
    json_builder_begin_array(builder);
    GPtrArray *entries = g_ptr_array_new();
    g_mutex_lock(&registry_mutex);
    GHashTableIter iterator; gpointer value;
    g_hash_table_iter_init(&iterator, by_id);
    while (g_hash_table_iter_next(&iterator, NULL, &value)) {
        Instance *entry = value;
        if (name[0] == '\0' || strcmp(name, gum_module_get_name(entry->module)) == 0)
            g_ptr_array_add(entries, entry);
    }
    g_ptr_array_sort(entries, compare_instances);
    guint end = MIN(entries->len, offset + limit);
    for (guint i = offset; i < end; ++i) {
        Instance *entry = g_ptr_array_index(entries, i);
        json_builder_begin_object(builder);
        describe(builder, entry->id, entry->module);
        json_builder_end_object(builder);
    }
    json_builder_end_array(builder);
    json_builder_set_member_name(builder, "total");
    json_builder_add_int_value(builder, entries->len);
    json_builder_set_member_name(builder, "next_offset");
    if (end < entries->len) json_builder_add_int_value(builder, end);
    else json_builder_add_null_value(builder);
    g_mutex_unlock(&registry_mutex);
    g_ptr_array_unref(entries);
    json_builder_end_object(builder);
    return to_json(builder);
}

static gboolean find_export(const GumExportDetails *details, gpointer data) {
    ExportSearch *search = data;
    if (details->type == GUM_EXPORT_FUNCTION &&
        (search->name == NULL || strcmp(search->name, details->name) == 0)) {
        search->address = details->address;
        search->matched_name = g_strdup(details->name);
        return FALSE;
    }
    return TRUE;
}

static gboolean find_range(const GumRangeDetails *details, gpointer data) {
    RangeSearch *search = data;
    const GumMemoryRange *range = details->range;
    if (search->address >= range->base_address && search->address - range->base_address < range->size) {
        search->executable = TRUE;
        return FALSE;
    }
    return TRUE;
}

static gboolean address_valid(GumModule *module, GumAddress address) {
    const GumMemoryRange *range = gum_module_get_range(module);
    if (address < range->base_address || address - range->base_address >= range->size) return FALSE;
    RangeSearch search = {.address = address};
    gum_module_enumerate_ranges(module, GUM_PAGE_EXECUTE, find_range, &search);
    return search.executable;
}

static gboolean is_live(const gchar *id, GumModule *module) {
    g_mutex_lock(&registry_mutex);
    Instance *current = g_hash_table_lookup(by_id, id);
    gboolean live = current != NULL && current->module == module;
    g_mutex_unlock(&registry_mutex);
    return live;
}

gchar *engine_modules_bind(EngineModules *self, const gchar *instance, gchar **error) {
    if (!refresh_live()) { *error = g_strdup("MODULE_BUSY: module map changed during binding"); return NULL; }
    if (g_hash_table_size(self->bindings) >= 64) {
        *error = g_strdup("RESOURCE_LIMIT: at most 64 instance bindings"); return NULL;
    }
    if (!have_linker_api) {
        *error = g_strdup("UNSUPPORTED: Android caller-address linker API unavailable"); return NULL;
    }
    g_mutex_lock(&registry_mutex);
    Instance *entry = g_hash_table_lookup(by_id, instance);
    GumModule *module = entry != NULL ? g_object_ref(entry->module) : NULL;
    g_mutex_unlock(&registry_mutex);
    if (module == NULL) { *error = g_strdup("STALE_INSTANCE: loaded instance no longer exists"); return NULL; }
    const GumMemoryRange *range = gum_module_get_range(module);
    const gchar *path = gum_module_get_path(module);
    gpointer pin = linker_api.dlopen(path, RTLD_NOW | RTLD_LOCAL | RTLD_NOLOAD,
                                    GSIZE_TO_POINTER(range->base_address));
    if (pin == NULL) {
        g_object_unref(module);
        *error = g_strdup("INSTANCE_PIN_FAILED: exact existing namespace handle unavailable");
        return NULL;
    }
    ExportSearch anchor = {0};
    gum_module_enumerate_exports(module, find_export, &anchor);
    gpointer resolved = pin != NULL && anchor.matched_name != NULL
        ? linker_api.dlsym(pin, anchor.matched_name, NULL, GSIZE_TO_POINTER(range->base_address)) : NULL;
    gboolean valid = resolved != NULL && GPOINTER_TO_SIZE(resolved) == anchor.address &&
                     address_valid(module, anchor.address) && is_live(instance, module);
    g_free(anchor.matched_name);
    if (!valid) {
        if (pin != NULL) dlclose(pin);
        g_object_unref(module);
        *error = g_strdup("INSTANCE_PIN_FAILED: cannot pin the exact existing mapping without loading a copy");
        return NULL;
    }
    BoundModule *binding = g_new0(BoundModule, 1);
    binding->id = ++self->next;
    binding->instance = g_strdup(instance);
    binding->module = module;
    binding->pin = pin;
    g_hash_table_insert(self->bindings, GUINT_TO_POINTER(binding->id), binding);
    JsonBuilder *builder = json_builder_new();
    json_builder_begin_object(builder);
    json_builder_set_member_name(builder, "binding");
    json_builder_add_int_value(builder, binding->id);
    describe(builder, instance, module);
    json_builder_set_member_name(builder, "strategy");
    json_builder_add_string_value(builder, "android-caller-address-noload");
    json_builder_end_object(builder);
    return to_json(builder);
}

gchar *engine_modules_resolve(EngineModules *self, guint id, const gchar *symbol, gchar **error) {
    if (!refresh_live()) { *error = g_strdup("MODULE_BUSY: module map changed during resolution"); return NULL; }
    BoundModule *binding = g_hash_table_lookup(self->bindings, GUINT_TO_POINTER(id));
    if (binding == NULL) { *error = g_strdup("STALE_BINDING: binding belongs to another connection or was released"); return NULL; }
    if (!is_live(binding->instance, binding->module)) {
        *error = g_strdup("STALE_INSTANCE: selected mapping was removed"); return NULL;
    }
    ExportSearch search = {.name = symbol};
    /* Enumerate the selected ELF's own defined FUNC exports: no dependency
     * fallback, IFUNC execution, or global dlsym interposition. */
    gum_module_enumerate_exports(binding->module, find_export, &search);
    g_free(search.matched_name);
    if (search.address == 0) { *error = g_strdup("SYMBOL_NOT_FOUND: no defined function export in the selected ELF"); return NULL; }
    if (!address_valid(binding->module, search.address)) {
        *error = g_strdup("SYMBOL_INSTANCE_MISMATCH: function does not belong to executable memory of this mapping"); return NULL;
    }
    JsonBuilder *builder = json_builder_new();
    json_builder_begin_object(builder);
    json_builder_set_member_name(builder, "binding");
    json_builder_add_int_value(builder, id);
    describe(builder, binding->instance, binding->module);
    json_builder_set_member_name(builder, "symbol");
    json_builder_add_string_value(builder, symbol);
    address_member(builder, "address", search.address);
    address_member(builder, "offset", search.address - gum_module_get_range(binding->module)->base_address);
    json_builder_set_member_name(builder, "kind");
    json_builder_add_string_value(builder, "elf-defined-function");
    json_builder_end_object(builder);
    return to_json(builder);
}

gboolean engine_modules_release(EngineModules *self, guint id, gchar **error) {
    if (!g_hash_table_remove(self->bindings, GUINT_TO_POINTER(id))) {
        *error = g_strdup("STALE_BINDING: unknown or released binding"); return FALSE;
    }
    refresh_live();
    return TRUE;
}

EngineModules *engine_modules_hold(EngineModules *self, guint id, gchar **error) {
    BoundModule *binding = g_hash_table_lookup(self->bindings, GUINT_TO_POINTER(id));
    if (binding == NULL) { *error = g_strdup("STALE_BINDING: binding belongs to another session"); return NULL; }
    EngineModules *lease = engine_modules_new();
    gchar *description = engine_modules_bind(lease, binding->instance, error);
    if (description == NULL) { engine_modules_free(lease); return NULL; }
    g_free(description);
    return lease;
}
