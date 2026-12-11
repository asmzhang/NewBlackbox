#include <jni.h>
#include <gum/gum.h>
#include <gumjs/gumscriptbackend.h>
#include <json-glib/json-glib.h>
#include <pthread.h>
#include <string.h>
#include "modules.h"

#define MAX_SCRIPTS 16
#define MAX_EVENTS 1024
#define MAX_QUEUE_BYTES (2 * 1024 * 1024)
#define MAX_MESSAGE_BYTES 32768
#define MAX_BINARY_BYTES 16384

typedef struct {
    GMutex mutex;
    GQueue events;
    gsize queued_bytes;
    guint64 sequence;
    guint64 dropped;
    guint next_id;
    GHashTable *scripts;
    GHashTable *bindings;   /* P22: id -> Binding, to cancel pending retries on unload */
    jobject loader;
    jobject calls;
    EngineModules *modules;
} Session;

typedef struct { Session *session; guint id; gchar *name; gchar *source; gint art_retries; } Binding;
typedef enum { LOAD, POST, UNLOAD, CLOSE } Operation;
typedef struct {
    Operation operation;
    Session *session;
    guint id;
    const gchar *name;
    const gchar *source;
    const gchar *message;
    GBytes *data;
    gchar *error;
    GMutex mutex;
    GCond condition;
    gboolean done;
} Command;

static GMainContext *runtime_context;
static GumScriptBackend *backend;
static GumInterceptor *interceptor;
static pthread_once_t initialized = PTHREAD_ONCE_INIT;
static JavaVM *runtime_vm;
static pthread_key_t runtime_jni_key;
static GMutex runtime_jni_mutex;
static GCond runtime_jni_condition;
static gboolean runtime_jni_ready;
static jint runtime_jni_status = JNI_ERR;
static volatile gint call_lease_count;
/* P22 early-window warm-up tracking. ART finishes coming up a few seconds
 * AFTER the engine's resident state is published; a realm whose Java.perform
 * runs inside that window throws one of the ART_WARMUP_* messages below
 * (frida-java-bridge 6.3.9: getApi() symbol probe fails and
 * instrumentArtMethodInvocationFromInterpreter finds no DoCall entries).
 * The engine therefore auto-reloads any script/keeper realm that died on
 * those exact messages instead of surfacing a permanent load failure. */
static volatile gint keeper_status;   /* 0 pending, 1 ok, -1 err */
static volatile gint keeper_retries;
static gboolean art_retry_job(gpointer data);
static gboolean keeper_retry(gpointer data);
static void load_java_bridge_keeper(void);
static void release_script(gpointer value);
static gboolean is_art_warmup_error(const gchar *desc);
static void attach_script_handlers(Session *session, Binding *binding, GumScript *script);

/* Process-wide Java Bridge carrier.
 *
 * The ART quick entrypoints are ONE process-wide piece of machine code and
 * frida-java-bridge's replacement registry is a process-scope resource, but
 * every GumScript is an isolated JS realm holding its own realm-bound copy of
 * that state (artQuickInterceptors, CModule tables allocated with Memory.alloc,
 * the taughtArt* flags).  Unloading one realm therefore writes a stale prologue
 * back over the shared entrypoint (killing another realm's live hook), or
 * branches through a CModule trampoline whose code page was freed with the
 * installing realm -> SIGBUS.  Ownership must live at process scope and never
 * in a realm.
 *
 * This carrier is native memory owned by this image.  It is NOT registered as
 * a QuickJS native resource, so realm teardown never frees it.  Exactly one
 * realm (the owner, seeded by an internal keeper script) creates the CModule
 * and publishes its function addresses here; every other realm reuses them
 * and never restores machine code while the process is alive.
 */
#define ENGINE_JBS_DATA_SIZE 64
#define ENGINE_JBS_FN_COUNT  12

/* Carrier data layout (offsets in bytes; written once by the owner realm and
 * only ever read afterwards — see android.js "ENGINE_FN_*" slot table, which
 * must stay index-aligned with ENGINE_JBS_FN_COUNT here):
 *   +0  GMutex lock               (owner-initialized, shared by all realms)
 *   +8  GHashTable *methods       replacement-method table (method -> clone)
 *   +16 GHashTable *replacements  reverse lookup (clone -> original)
 *   +24 gpointer last_seen_art_method
 *   +32 gint32 instrumented flag  (ART quick entrypoints patched)
 *   +40 gint32 replacements-taught flag
 * The published fns[0..11] slot table (which CModule symbol lands in which
 * slot, incl. slot 10 = atomic compare-and-delete variant of slot 1 and
 * slot 11 = reserved/NULL) is documented in android.js next to the
 * ENGINE_FN_* constants — the two tables must stay index-aligned.

/* Carrier status: 0 = not published, 1 = published & ready, 2 = failed. */
#define ENGINE_JBS_STATUS_PENDING   0
#define ENGINE_JBS_STATUS_READY     1
#define ENGINE_JBS_STATUS_FAILED    2

typedef struct {
    GMutex lock;
    gpointer data;
    gsize data_size;
    gpointer fns[ENGINE_JBS_FN_COUNT];
    gint claimed;
    gint status;
} EngineJavaBridgeCarrier;

static EngineJavaBridgeCarrier java_bridge_carrier;
static gboolean java_bridge_carrier_ready;
/* Never-unloaded owner realm. Holds the process-lifetime CModule/ART patch. */
static GumScript *java_bridge_keeper;

static void engine_jbs_init(void) {
    if (java_bridge_carrier_ready) return;
    java_bridge_carrier.data_size = ENGINE_JBS_DATA_SIZE;
    java_bridge_carrier.data = g_malloc0(ENGINE_JBS_DATA_SIZE);
    g_mutex_init(&java_bridge_carrier.lock);
    java_bridge_carrier_ready = TRUE;
}

gpointer engine_jbs_data(gsize *size) {
    engine_jbs_init();
    if (size != NULL) *size = java_bridge_carrier.data_size;
    return java_bridge_carrier.data;
}

gboolean engine_jbs_claim(void) {
    gboolean claimed;
    engine_jbs_init();
    g_mutex_lock(&java_bridge_carrier.lock);
    claimed = !java_bridge_carrier.claimed;
    if (claimed) java_bridge_carrier.claimed = TRUE;
    g_mutex_unlock(&java_bridge_carrier.lock);
    return claimed;
}

/* Only the realm that won claim() may publish or fail the carrier. Publishing
 * is the LAST step of owner bootstrap: by the time status becomes READY every
 * shared ART/GC hook is already installed, so a client can never observe a
 * "published but not hooked" state. */
void engine_jbs_publish(gpointer *fns, gint count) {
    gint i;
    engine_jbs_init();
    g_mutex_lock(&java_bridge_carrier.lock);
    if (!java_bridge_carrier.claimed) {
        g_mutex_unlock(&java_bridge_carrier.lock);
        return;
    }
    for (i = 0; i < ENGINE_JBS_FN_COUNT && i < count; i++)
        java_bridge_carrier.fns[i] = fns[i];
    g_atomic_int_set(&java_bridge_carrier.status, ENGINE_JBS_STATUS_READY);
    g_mutex_unlock(&java_bridge_carrier.lock);
}

void engine_jbs_fail(void) {
    engine_jbs_init();
    g_mutex_lock(&java_bridge_carrier.lock);
    /* A failed bootstrap must be terminal: reset claim so no later realm can
     * publish over a half-initialised state, and wake all waiters with FAILED. */
    java_bridge_carrier.claimed = TRUE;
    g_atomic_int_set(&java_bridge_carrier.status, ENGINE_JBS_STATUS_FAILED);
    g_mutex_unlock(&java_bridge_carrier.lock);
}

gpointer engine_jbs_fns(void) {
    gpointer result = NULL;
    gint status;
    gint spins = 0;
    engine_jbs_init();
    /* Wait for an explicit READY or FAILED transition. A bounded spin prevents
     * a permanent hang if the keeper script throws before it can call fail(). */
    for (;;) {
        status = g_atomic_int_get(&java_bridge_carrier.status);
        if (status != ENGINE_JBS_STATUS_PENDING) break;
        if (++spins > 10000) { /* ~10 s at 1 ms */
            g_warning("P18: Java Bridge owner bootstrap timed out");
            return NULL;
        }
        g_usleep(1000);
    }
    if (status != ENGINE_JBS_STATUS_READY) return NULL;
    g_mutex_lock(&java_bridge_carrier.lock);
    if (g_atomic_int_get(&java_bridge_carrier.status) == ENGINE_JBS_STATUS_READY)
        result = java_bridge_carrier.fns;
    g_mutex_unlock(&java_bridge_carrier.lock);
    return result;
}

static void detach_runtime_jni(gpointer value) {
    JavaVM *vm = value;
    if (vm != NULL) (*vm)->DetachCurrentThread(vm);
}

static void attach_script_thread(gpointer unused) {
    (void) unused;
    JNIEnv *env = NULL;
    jint status = runtime_vm != NULL
        ? (*runtime_vm)->GetEnv(runtime_vm, (void **) &env, JNI_VERSION_1_6) : JNI_ERR;
    if (status == JNI_EDETACHED) {
        JavaVMAttachArgs args = { JNI_VERSION_1_6, "engine-gum-js", NULL };
        status = (*runtime_vm)->AttachCurrentThreadAsDaemon(runtime_vm, &env, &args);
        if (status == JNI_OK) pthread_setspecific(runtime_jni_key, runtime_vm);
    }
    g_mutex_lock(&runtime_jni_mutex);
    runtime_jni_status = status;
    runtime_jni_ready = TRUE;
    g_cond_signal(&runtime_jni_condition);
    g_mutex_unlock(&runtime_jni_mutex);
}

static void throw_state(JNIEnv *env, const gchar *message) {
    jclass type = (*env)->FindClass(env, "java/lang/IllegalStateException");
    if (type != NULL) (*env)->ThrowNew(env, type, message);
}

static gchar *read_bytes(JNIEnv *env, jbyteArray value) {
    if (value == NULL) return g_strdup("");
    jsize length = (*env)->GetArrayLength(env, value);
    gchar *copy = g_malloc((gsize) length + 1);
    (*env)->GetByteArrayRegion(env, value, 0, length, (jbyte *) copy);
    copy[length] = '\0';
    return copy;
}

static jbyteArray as_bytes(JNIEnv *env, const gchar *value) {
    jsize length = (jsize) strlen(value);
    jbyteArray array = (*env)->NewByteArray(env, length);
    if (array != NULL) (*env)->SetByteArrayRegion(env, array, 0, length, (const jbyte *) value);
    return array;
}

static gchar *serialize(JsonBuilder *builder) {
    JsonGenerator *generator = json_generator_new();
    JsonNode *root = json_builder_get_root(builder);
    json_generator_set_root(generator, root);
    gchar *text = json_generator_to_data(generator, NULL);
    json_node_free(root);
    g_object_unref(generator);
    return text;
}

static void on_message(const gchar *message, GBytes *data, gpointer user_data) {
    Binding *binding = user_data;
    Session *session = binding->session;
    gsize data_size = data != NULL ? g_bytes_get_size(data) : 0;
    g_mutex_lock(&session->mutex);
    guint64 sequence = ++session->sequence;
    if (strlen(message) > MAX_MESSAGE_BYTES || data_size > MAX_BINARY_BYTES) {
        session->dropped++;
        g_mutex_unlock(&session->mutex);
        return;
    }
    JsonParser *parser = json_parser_new();
    if (!json_parser_load_from_data(parser, message, -1, NULL)) {
        session->dropped++;
        g_object_unref(parser);
        g_mutex_unlock(&session->mutex);
        return;
    }
    /* P22: a realm that died on an ART warm-up error gets reloaded
     * automatically instead of staying permanently broken. Detection runs on
     * the JSON before the event is queued; the retry itself is dispatched to
     * the runtime loop (never the JS thread). */
    {
        JsonNode *root = json_parser_get_root(parser);
        if (root != NULL && json_node_get_node_type(root) == JSON_NODE_OBJECT &&
            binding->source != NULL) {
            JsonObject *obj = json_node_get_object(root);
            const gchar *type = json_object_has_member(obj, "type")
                ? json_object_get_string_member(obj, "type") : NULL;
            if (type != NULL && strcmp(type, "error") == 0) {
                const gchar *desc = json_object_has_member(obj, "description")
                    ? json_object_get_string_member(obj, "description") : NULL;
                if (desc != NULL && is_art_warmup_error(desc) &&
                    g_atomic_int_get(&binding->art_retries) < 60) {
                    g_atomic_int_inc(&binding->art_retries);
                    g_main_context_invoke_full(runtime_context, G_PRIORITY_DEFAULT,
                                               art_retry_job, binding, NULL);
                }
            }
        }
    }
    JsonBuilder *builder = json_builder_new();
    json_builder_begin_object(builder);
    json_builder_set_member_name(builder, "sequence");
    json_builder_add_int_value(builder, (gint64) sequence);
    json_builder_set_member_name(builder, "script_id");
    json_builder_add_int_value(builder, binding->id);
    json_builder_set_member_name(builder, "monotonic_us");
    json_builder_add_int_value(builder, g_get_monotonic_time());
    json_builder_set_member_name(builder, "message");
    json_builder_add_value(builder, json_node_copy(json_parser_get_root(parser)));
    if (data != NULL) {
        gchar *encoded = g_base64_encode(g_bytes_get_data(data, NULL), data_size);
        json_builder_set_member_name(builder, "data_base64");
        json_builder_add_string_value(builder, encoded);
        g_free(encoded);
    }
    json_builder_end_object(builder);
    gchar *event = serialize(builder);
    gsize size = strlen(event);
    while (!g_queue_is_empty(&session->events) &&
           (session->events.length >= MAX_EVENTS || session->queued_bytes + size > MAX_QUEUE_BYTES)) {
        gchar *old = g_queue_pop_head(&session->events);
        session->queued_bytes -= strlen(old);
        g_free(old);
        session->dropped++;
    }
    g_queue_push_tail(&session->events, event);
    session->queued_bytes += size;
    g_object_unref(builder);
    g_object_unref(parser);
    g_mutex_unlock(&session->mutex);
}

/* P22: exact warm-up failure fingerprints from frida-java-bridge 6.3.9
 * (android.js getApi() / instrumentArtMethodInvocationFromInterpreter /
 * tryGetArtClassLinkerSpec). Only these justify an automatic reload; every
 * other script error still surfaces to the user untouched. */
static gboolean is_art_warmup_error(const gchar *desc) {
    static const gchar *fingerprints[] = {
        "Unable to find method invocation in ART",
        "Unable to determine ClassLinker field offsets",
        "Unable to parse ART internals",
        NULL
    };
    for (gint i = 0; fingerprints[i] != NULL; i++)
        if (strstr(desc, fingerprints[i]) != NULL) return TRUE;
    return FALSE;
}

/* Shared by LOAD and the P22 retry path: the P18b sacrificial-arm prefix must
 * precede the user's source in every realm, first-load or reload alike. */
static gchar *make_script_source(Session *session, const gchar *user_source) {
    gchar *prefix = g_strdup_printf(
        "globalThis.__engineExecutorRef=ptr('%p');\n"
        "Java.perform(function(){ Java.classFactory.loader = Java.cast(ptr('%p'),"
        " Java.use('java.lang.ClassLoader')); });\n"
        "Java.perform(function(){ try { var S=Java.use('java.lang.System');"
        " var o=S.getSecurityManager;"
        " try{S.getSecurityManager.implementation=function(){return o.call(S);};}catch(e){}"
        " try{S.getSecurityManager.implementation=function(){return o.call(S);};}catch(e){}"
        " try{S.getSecurityManager.implementation=null;}catch(e){}"
        " }catch(e){} });\n",
        (void *) session->calls, (void *) session->loader);
    gchar *source = g_strconcat(prefix, user_source, NULL);
    g_free(prefix);
    return source;
}

static void attach_script_handlers(Session *session, Binding *binding, GumScript *script) {
#ifdef ENGINE_STANDARD_GADGET
    extern void engine_standard_prepare_script(GumScript *script);
    engine_standard_prepare_script(script);
#else
    (void) session;
#endif
    gum_script_set_message_handler(script, on_message, binding, g_free);
    g_hash_table_insert(session->scripts, GUINT_TO_POINTER(binding->id), script);
    gum_script_load_sync(script, NULL);
}

/* P22: reload a realm whose Java.perform died on an ART warm-up error. The
 * failed realm never reached the ART entry-point patch step (that step runs
 * after the throwing checks), so unloading it is conflict-free. Runs on the
 * runtime loop thread; load_sync is safe there (same pattern as LOAD). */
static gboolean art_retry_job(gpointer data) {
    Binding *binding = data;
    Session *session = binding->session;
    if (binding->source == NULL)  /* unloaded while a retry was pending */
        return G_SOURCE_REMOVE;
    GumScript *old = g_hash_table_lookup(session->scripts, GUINT_TO_POINTER(binding->id));
    if (old != NULL) {
        gum_script_set_message_handler(old, NULL, NULL, NULL);
        g_hash_table_steal(session->scripts, GUINT_TO_POINTER(binding->id));
        release_script(old);
    }
    gchar *source = make_script_source(session, binding->source);
    GError *error = NULL;
    GumScript *script = gum_script_backend_create_sync(backend, binding->name, source,
                                                       NULL, NULL, &error);
    g_free(source);
    if (error != NULL || script == NULL) {
        g_warning("P22 art retry: create failed (%s); scheduling another attempt",
                  error != NULL ? error->message : "no script");
        g_clear_error(&error);
        g_timeout_add(500, art_retry_job, binding);
        return G_SOURCE_REMOVE;
    }
    attach_script_handlers(session, binding, script);
    return G_SOURCE_REMOVE;
}

static void release_script(gpointer value) {
    GumScript *script = value;
    gum_script_unload_sync(script, NULL);
    gum_script_set_message_handler(script, NULL, NULL, NULL);
    g_object_unref(script);
}

static gboolean perform(gpointer data) {
    Command *command = data;
    Session *session = command->session;
    if (runtime_jni_status != JNI_OK && command->operation != CLOSE) {
        command->error = g_strdup("JNI_ATTACH_FAILED: cannot attach shared GumJS thread");
        goto done;
    }
    switch (command->operation) {
        case LOAD: {
            if (g_hash_table_size(session->scripts) >= MAX_SCRIPTS) {
                command->error = g_strdup("RESOURCE_LIMIT: at most 16 scripts per session");
                break;
            }
            /* P18b: prime this realm's Java Bridge. The FIRST .implementation arm in a
             * fresh realm throws 'Unable to find method invocation in ART' (the bridge
             * sets its taught flag before an API-34+ DoCall search that finds nothing),
             * and the GetOatQuickMethodHeader hook that makes replacements fire is only
             * installed by the SECOND arm. Burning the first arm on a cold method
             * (System.getSecurityManager) makes every subsequent business arm clean and
             * effective (verified by mech6q: B1/B3 ARMED, active calls intercepted).
             * The throw is swallowed; the second arm completes the teach; the revert
             * leaves the sacrificial method untouched. Upstream multi-script limitation
             * ('Already replaced by another script') is unchanged and documented. */
            gchar *source = make_script_source(session, command->source);
            GError *error = NULL;
            GumScript *script = gum_script_backend_create_sync(backend, command->name, source,
                                                               NULL, NULL, &error);
            g_free(source);
            if (error != NULL || script == NULL) {
                command->error = g_strdup_printf("SCRIPT_COMPILE: %s", error != NULL ? error->message : "no script");
                g_clear_error(&error);
                break;
            }
            Binding *binding = g_new0(Binding, 1);
            binding->session = session;
            binding->id = ++session->next_id;
            command->id = binding->id;
            binding->name = g_strdup(command->name);
            binding->source = g_strdup(command->source);
            g_hash_table_insert(session->bindings, GUINT_TO_POINTER(binding->id), binding);
            attach_script_handlers(session, binding, script);
            break;
        }
        case POST: {
            GumScript *script = g_hash_table_lookup(session->scripts, GUINT_TO_POINTER(command->id));
            if (script == NULL) command->error = g_strdup("STALE_SCRIPT: script belongs to another session or was unloaded");
            else gum_script_post(script, command->message, command->data);
            break;
        }
        case UNLOAD:
            if (!g_hash_table_remove(session->scripts, GUINT_TO_POINTER(command->id)))
                command->error = g_strdup("STALE_SCRIPT: script belongs to another session or was unloaded");
            else {
                /* P22: cancel any queued ART warm-up retry for this script. */
                Binding *binding = g_hash_table_lookup(session->bindings, GUINT_TO_POINTER(command->id));
                if (binding != NULL) {
                    g_free(binding->name); binding->name = NULL;
                    g_free(binding->source); binding->source = NULL;
                }
            }
            break;
        case CLOSE:
            g_hash_table_remove_all(session->scripts);
            g_hash_table_remove_all(session->bindings);
            break;
    }
done:
    g_mutex_lock(&command->mutex);
    command->done = TRUE;
    g_cond_signal(&command->condition);
    g_mutex_unlock(&command->mutex);
    return G_SOURCE_REMOVE;
}

/* Create the process-lifetime Java Bridge owner realm. It is never placed in a
 * Session, never unloaded, and its only job is to create the shared CModule and
 * install the shared ART/GC interception at startup. User/probe realms become
 * clients and only read/write the shared replacement table. */
static void keeper_on_message(const gchar *message, GBytes *data, gpointer user_data) {
    (void) data;
    (void) user_data;
    g_warning("P18 keeper: %s", message);
    /* P22: feed the retry loop. The keeper script sends these via send(); the
     * message is a JSON envelope whose payload starts with 'P18 KEEPER_'. */
    if (strstr(message, "P18 KEEPER_OK") != NULL)
        g_atomic_int_set(&keeper_status, 1);
    else if (strstr(message, "P18 KEEPER_ERR") != NULL)
        g_atomic_int_set(&keeper_status, -1);
}

/* P22: called from the runtime loop (never the JS thread, so load_sync is
 * safe). Reloads the keeper realm every 500 ms until Java.perform succeeds;
 * gives up after ~30 s and fails the carrier explicitly. */
static gboolean keeper_retry(gpointer data) {
    (void) data;
    if (g_atomic_int_get(&keeper_status) == 1) return G_SOURCE_REMOVE;
    if (g_atomic_int_add(&keeper_retries, 1) > 60) {
        g_warning("P22: keeper never warmed up after 30s; failing carrier");
        engine_jbs_fail();
        return G_SOURCE_REMOVE;
    }
    if (java_bridge_keeper != NULL) {
        gum_script_set_message_handler(java_bridge_keeper, NULL, NULL, NULL);
        g_object_unref(java_bridge_keeper);
        java_bridge_keeper = NULL;
    }
    load_java_bridge_keeper();
    return G_SOURCE_CONTINUE;
}

static void load_java_bridge_keeper(void) {
    static const gchar *source =
        "globalThis.__ENGINE_KEEPER__ = true;\n"
        "try {\n"
        "  Java.perform(function () { Java.use('java.lang.Object'); });\n"
        "  send('P18 KEEPER_OK');\n"
        "} catch (e) {\n"
        "  send('P18 KEEPER_ERR ' + String(e) + ' STACK ' + String(e.stack));\n"
        "}\n";
    GError *error = NULL;
    GumScript *script = gum_script_backend_create_sync(backend, "engine-java-keeper",
        source, NULL, NULL, &error);
    if (error != NULL || script == NULL) {
        g_warning("P18: failed to create Java Bridge keeper: %s",
                  error != NULL ? error->message : "no script");
        g_clear_error(&error);
        engine_jbs_fail();
        return;
    }
#ifdef ENGINE_STANDARD_GADGET
    extern void engine_standard_prepare_script(GumScript *script);
    engine_standard_prepare_script(script);
#endif
    gum_script_set_message_handler(script, keeper_on_message, NULL, NULL);
    /* gum_script_load_sync's second argument is a GCancellable, NOT GError**;
     * the API also discards load errors internally (propagate_pointer(..., NULL)).
     * Owner bootstrap success is observed via the carrier status machine
     * (READY / FAILED / bounded timeout), not through a GError here. */
    gum_script_load_sync(script, NULL);
    /* Permanent reference: the keeper is intentionally never freed. */
    java_bridge_keeper = script;
}

static gpointer runtime_thread(gpointer unused) {
    (void) unused;
    g_main_context_push_thread_default(runtime_context);
    /* P22: if the keeper realm died inside the ART warm-up window, start the
     * bounded reload loop now that a main loop exists to drive it. */
    if (g_atomic_int_get(&keeper_status) != 1)
        g_timeout_add(500, keeper_retry, NULL);
    GMainLoop *loop = g_main_loop_new(runtime_context, FALSE);
    g_main_loop_run(loop);
    return NULL;
}

static void initialize_runtime(void) {
    /* Frida's GLib is explicitly initialized by Gum. No GLib primitive,
     * including g_once_init_enter(), is usable before this call. */
#ifdef ENGINE_STANDARD_GADGET
    extern void engine_standard_start(void);
    engine_standard_start();
#else
    gum_init_embedded();
    gio_init();
#endif
    pthread_key_create(&runtime_jni_key, detach_runtime_jni);
    g_mutex_init(&runtime_jni_mutex);
    g_cond_init(&runtime_jni_condition);
    interceptor = gum_interceptor_obtain();
    runtime_context = g_main_context_new();

    backend = gum_script_backend_obtain_qjs();
    /* GumJS executes scripts on its scheduler thread. Attach it to JNI before
     * the keeper calls Java.perform, and let that attachment live with the
     * thread for the lifetime of the process. */
    g_mutex_lock(&runtime_jni_mutex);
    gum_script_scheduler_push_job_on_js_thread(gum_script_backend_get_scheduler(),
        G_PRIORITY_HIGH, attach_script_thread, NULL, NULL);
    while (!runtime_jni_ready) g_cond_wait(&runtime_jni_condition, &runtime_jni_mutex);
    g_mutex_unlock(&runtime_jni_mutex);

    /* Seed the owner realm synchronously: by the time ensure_runtime() returns
     * to Java (and the resident state file is published), the shared CModule
     * has been created and every function address has been published. A client
     * script therefore can never run before the keeper and deadlock on fns(). */
    load_java_bridge_keeper();

    GThread *thread = g_thread_new("engine-gum-loop", runtime_thread, NULL);
    g_thread_unref(thread);
}

static void ensure_runtime(void) {
    pthread_once(&initialized, initialize_runtime);
}

static gboolean execute(JNIEnv *env, Command *command) {
    g_mutex_init(&command->mutex);
    g_cond_init(&command->condition);
    g_mutex_lock(&command->mutex);
    GSource *source = g_idle_source_new();
    g_source_set_callback(source, perform, command, NULL);
    g_source_attach(source, runtime_context);
    g_source_unref(source);
    while (!command->done) g_cond_wait(&command->condition, &command->mutex);
    g_mutex_unlock(&command->mutex);
    g_mutex_clear(&command->mutex);
    g_cond_clear(&command->condition);
    if (command->error == NULL) return TRUE;
    throw_state(env, command->error);
    g_free(command->error);
    return FALSE;
}

JNIEXPORT jint JNICALL JNI_OnLoad(JavaVM *vm, void *reserved) {
    (void) reserved;
    runtime_vm = vm;
    return JNI_VERSION_1_6;
}

JNIEXPORT jlong JNICALL Java_dev_nativeengine_InstrumentationSession_nativeCreate(JNIEnv *env, jclass type, jobject loader, jobject calls) {
    (void) type;
    ensure_runtime();
    Session *session = g_new0(Session, 1);
    g_mutex_init(&session->mutex);
    g_queue_init(&session->events);
    session->scripts = g_hash_table_new_full(g_direct_hash, g_direct_equal, NULL, release_script);
    session->bindings = g_hash_table_new_full(g_direct_hash, g_direct_equal, NULL, NULL);
    session->loader = (*env)->NewGlobalRef(env, loader);
    session->calls = (*env)->NewGlobalRef(env, calls);
    session->modules = engine_modules_new();
    return (jlong) (guintptr) session;
}

JNIEXPORT jint JNICALL Java_dev_nativeengine_InstrumentationSession_nativeLoad(JNIEnv *env, jclass type, jlong handle, jbyteArray name, jbyteArray source) {
    (void) type;
    gchar *name_text = read_bytes(env, name), *source_text = read_bytes(env, source);
    Command command = {.operation = LOAD, .session = (Session *) (guintptr) handle,
                       .name = name_text, .source = source_text};
    execute(env, &command);
    g_free(name_text); g_free(source_text);
    return (jint) command.id;
}

JNIEXPORT void JNICALL Java_dev_nativeengine_InstrumentationSession_nativePost(JNIEnv *env, jclass type, jlong handle, jint id, jbyteArray message, jbyteArray binary) {
    (void) type;
    gchar *text = read_bytes(env, message);
    GBytes *data = NULL;
    if (binary != NULL) {
        jsize length = (*env)->GetArrayLength(env, binary);
        gpointer buffer = g_malloc(MAX(1, length));
        (*env)->GetByteArrayRegion(env, binary, 0, length, buffer);
        data = g_bytes_new_take(buffer, (gsize) length);
    }
    Command command = {.operation = POST, .session = (Session *) (guintptr) handle,
                       .id = (guint) id, .message = text, .data = data};
    execute(env, &command);
    g_free(text);
    if (data != NULL) g_bytes_unref(data);
}

JNIEXPORT void JNICALL Java_dev_nativeengine_InstrumentationSession_nativeUnload(JNIEnv *env, jclass type, jlong handle, jint id) {
    (void) type;
    Command command = {.operation = UNLOAD, .session = (Session *) (guintptr) handle, .id = (guint) id};
    execute(env, &command);
}

JNIEXPORT jboolean JNICALL Java_dev_nativeengine_InstrumentationSession_nativeEnterTargetCall(JNIEnv *env, jclass type) {
    (void) env; (void) type;
    /* The RPC worker also touches GLib, which marks it as an internal thread.
     * Only its explicit target-call interval should receive user hooks. */
    return gum_interceptor_maybe_unignore_current_thread(interceptor) ? JNI_TRUE : JNI_FALSE;
}

JNIEXPORT void JNICALL Java_dev_nativeengine_InstrumentationSession_nativeLeaveTargetCall(JNIEnv *env, jclass type, jboolean restore) {
    (void) env; (void) type;
    if (restore) gum_interceptor_ignore_current_thread(interceptor);
}

JNIEXPORT jbyteArray JNICALL Java_dev_nativeengine_InstrumentationSession_nativePoll(JNIEnv *env, jclass type, jlong handle, jint maximum) {
    (void) type;
    Session *session = (Session *) (guintptr) handle;
    g_mutex_lock(&session->mutex);
    JsonBuilder *builder = json_builder_new();
    json_builder_begin_object(builder);
    json_builder_set_member_name(builder, "events");
    json_builder_begin_array(builder);
    for (int i = 0; i < maximum && !g_queue_is_empty(&session->events); ++i) {
        gchar *event = g_queue_pop_head(&session->events);
        session->queued_bytes -= strlen(event);
        JsonParser *parser = json_parser_new();
        json_parser_load_from_data(parser, event, -1, NULL);
        json_builder_add_value(builder, json_node_copy(json_parser_get_root(parser)));
        g_object_unref(parser);
        g_free(event);
    }
    json_builder_end_array(builder);
    json_builder_set_member_name(builder, "dropped_total");
    json_builder_add_int_value(builder, (gint64) session->dropped);
    json_builder_set_member_name(builder, "remaining");
    json_builder_add_int_value(builder, session->events.length);
    json_builder_end_object(builder);
    gchar *text = serialize(builder);
    g_object_unref(builder);
    g_mutex_unlock(&session->mutex);
    jbyteArray result = as_bytes(env, text);
    g_free(text);
    return result;
}

JNIEXPORT void JNICALL Java_dev_nativeengine_InstrumentationSession_nativeClose(JNIEnv *env, jclass type, jlong handle) {
    (void) type;
    Session *session = (Session *) (guintptr) handle;
    Command command = {.operation = CLOSE, .session = session};
    execute(env, &command);
    engine_modules_free(session->modules);
    g_hash_table_unref(session->scripts);
    (*env)->DeleteGlobalRef(env, session->loader);
    (*env)->DeleteGlobalRef(env, session->calls);
    g_queue_clear_full(&session->events, g_free);
    g_mutex_clear(&session->mutex);
    g_free(session);
}

static jbyteArray module_result(JNIEnv *env, gchar *result, gchar *error) {
    if (error != NULL) {
        throw_state(env, error);
        g_free(error);
        g_free(result);
        return NULL;
    }
    jbyteArray bytes = as_bytes(env, result);
    g_free(result);
    return bytes;
}

JNIEXPORT jbyteArray JNICALL Java_dev_nativeengine_InstrumentationSession_nativeInstances(JNIEnv *env, jclass type, jlong handle, jbyteArray name, jint offset, jint limit) {
    (void) type;
    Session *session = (Session *) (guintptr) handle;
    gchar *filter = read_bytes(env, name);
    gchar *error = NULL;
    gchar *result = engine_modules_list(session->modules, filter, (guint) offset, (guint) limit, &error);
    g_free(filter);
    return module_result(env, result, error);
}

JNIEXPORT jbyteArray JNICALL Java_dev_nativeengine_InstrumentationSession_nativeBind(JNIEnv *env, jclass type, jlong handle, jbyteArray instance) {
    (void) type;
    Session *session = (Session *) (guintptr) handle;
    gchar *id = read_bytes(env, instance), *error = NULL;
    gchar *result = engine_modules_bind(session->modules, id, &error);
    g_free(id);
    return module_result(env, result, error);
}

JNIEXPORT jbyteArray JNICALL Java_dev_nativeengine_InstrumentationSession_nativeResolve(JNIEnv *env, jclass type, jlong handle, jint binding, jbyteArray symbol) {
    (void) type;
    Session *session = (Session *) (guintptr) handle;
    gchar *name = read_bytes(env, symbol), *error = NULL;
    gchar *result = engine_modules_resolve(session->modules, (guint) binding, name, &error);
    g_free(name);
    return module_result(env, result, error);
}

JNIEXPORT void JNICALL Java_dev_nativeengine_InstrumentationSession_nativeRelease(JNIEnv *env, jclass type, jlong handle, jint binding) {
    (void) type;
    Session *session = (Session *) (guintptr) handle;
    if (g_hash_table_size(session->scripts) != 0) {
        throw_state(env, "RESOURCE_BUSY: unload scripts before releasing instance pins");
        return;
    }
    gchar *error = NULL;
    engine_modules_release(session->modules, (guint) binding, &error);
    if (error != NULL) { throw_state(env, error); g_free(error); }
}

JNIEXPORT jlong JNICALL Java_dev_nativeengine_InstrumentationSession_nativeHoldLease(JNIEnv *env, jclass type, jlong handle, jint binding) {
    (void) type;
    Session *session = (Session *) (guintptr) handle;
    gchar *error = NULL;
    EngineModules *lease = engine_modules_hold(session->modules, (guint) binding, &error);
    if (error != NULL) { throw_state(env, error); g_free(error); }
    if (lease != NULL) g_atomic_int_inc(&call_lease_count);
    return (jlong) (guintptr) lease;
}

JNIEXPORT void JNICALL Java_dev_nativeengine_InstrumentationSession_nativeReleaseLease(JNIEnv *env, jclass type, jlong handle) {
    (void) env; (void) type;
    engine_modules_free((EngineModules *) (guintptr) handle);
    g_atomic_int_add(&call_lease_count, -1);
}

JNIEXPORT jint JNICALL Java_dev_nativeengine_InstrumentationSession_nativeLeaseCount(JNIEnv *env, jclass type) {
    (void) env; (void) type;
    return g_atomic_int_get(&call_lease_count);
}

JNIEXPORT void JNICALL Java_dev_nativeengine_InstrumentationSession_nativeReleasePrivate(JNIEnv *env, jclass type, jlong handle, jint binding) {
    (void) type;
    Session *session = (Session *) (guintptr) handle;
    gchar *error = NULL;
    /* Only unpublished resident bindings: a submitted call already holds its
     * own lease, or the sole owning observer script has been unloaded. The
     * conservative guard for ordinary shared bindings remains unchanged. */
    engine_modules_release(session->modules, (guint) binding, &error);
    if (error != NULL) { throw_state(env, error); g_free(error); }
}
