#include <gum/gum.h>
#include <jni.h>
#include <fcntl.h>
#include <unistd.h>
#include <stdio.h>
#include <gumjs/gumscriptbackend.h>

typedef struct _FridaGadgetLocation FridaGadgetLocation;
extern FridaGadgetLocation *frida_gadget_location;
extern void frida_gadget_location_get_range(FridaGadgetLocation *location, GumMemoryRange *range);

extern void frida_gadget_load(GumMemoryRange *range, const gchar *config, gint *result);
static int listen_port;
static char listen_token[65];

static void prepare_script(gpointer data) {
    GumMemoryRange range;
    frida_gadget_location_get_range(frida_gadget_location, &range);
    /* Match Frida ScriptEngine: the invader is cloaked, so JS module/range
     * enumeration cannot supply this mandatory Stalker exclusion. */
    gum_stalker_exclude(gum_script_get_stalker(data), &range);
}

void engine_standard_prepare_script(GumScript *script) {
    gum_script_scheduler_push_job_on_js_thread(gum_script_backend_get_scheduler(),
        G_PRIORITY_DEFAULT, prepare_script, g_object_ref(script), g_object_unref);
}

void engine_gadget_defer(GumMemoryRange *range, const gchar *config, gint *result) {
    (void) range; (void) config; (void) result;
}

void engine_standard_start(void) {
    unsigned char random[32];
    int fd = open("/dev/urandom", O_RDONLY | O_CLOEXEC);
    if (fd < 0) return;
    ssize_t count = read(fd, random, sizeof(random));
    close(fd);
    if (count != sizeof(random)) return;
    for (int i = 0; i != 32; ++i) snprintf(listen_token + i * 2, 3, "%02x", random[i]);
    char config[512];
    snprintf(config, sizeof(config),
        "{\"interaction\":{\"type\":\"listen\",\"address\":\"127.0.0.1\",\"port\":%d,"
        "\"on_port_conflict\":\"pick-next\",\"on_load\":\"resume\",\"token\":\"%s\"},"
        "\"runtime\":\"qjs\",\"teardown\":\"minimal\"}", 28000 + getpid() % 1000, listen_token);
    frida_gadget_load(NULL, config, &listen_port);
}

JNIEXPORT jstring JNICALL Java_dev_nativeengine_InstrumentationSession_nativeStandardEndpoint(JNIEnv *env, jclass type) {
    (void) type;
    char json[256];
    snprintf(json, sizeof(json), "{\"port\":%d,\"token\":\"%s\",\"runtime\":\"standard-gadget-shared\"}", listen_port, listen_token);
    return (*env)->NewStringUTF(env, json);
}
