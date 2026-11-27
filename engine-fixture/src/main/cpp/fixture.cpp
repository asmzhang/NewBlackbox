#include <cstdint>
#include <cstring>
#include <jni.h>
static int initialized = 0;
static int instance_value = 0;
__attribute__((constructor)) static void initialize() { initialized = 1; }
extern "C" {
int fixture_initialized() { return initialized; }
std::uintptr_t fixture_instance_cookie() { return reinterpret_cast<std::uintptr_t>(&instance_value); }
int fixture_get_value() { return instance_value; }
int fixture_set_value(int value) { instance_value = value; return value; }
__attribute__((noinline)) int fixture_add(int left, int right) { return left + right; }
static volatile int trace_sink;
__attribute__((noinline)) int fixture_step(int value) { trace_sink = value; return value; }
__attribute__((noinline)) int fixture_trace(int rounds) {
    int sum = 0;
    for (int i = 0; i < rounds; ++i) sum += fixture_step(i);
    return sum;
}
std::int64_t fixture_wide(std::int64_t value) { return value + 0x100000000LL; }
double fixture_mix(int left, double value, float scale, std::int64_t tail) {
    return left + value * scale + static_cast<double>(tail);
}
int fixture_string_length(const char* text) { return static_cast<int>(std::strlen(text)); }
int fixture_checksum(const unsigned char* bytes, int length) {
    int sum = 0;
    for (int i = 0; i < length; ++i) sum += bytes[i];
    return sum;
}
int fixture_stack(int a,int b,int c,int d,int e,int f,int g,int h,int i,int j) {
    return a+b+c+d+e+f+g+h+i+j;
}
}
static jint native_add(JNIEnv*, jclass, jint left, jint right) { return fixture_add(left, right); }
static jint native_trace(JNIEnv*, jclass, jint rounds) { return fixture_trace(rounds); }
static jlong native_cookie(JNIEnv*, jclass) { return static_cast<jlong>(fixture_instance_cookie()); }
static jstring native_round_trip(JNIEnv* env, jclass type, jstring text) {
    auto helper = env->GetStaticMethodID(type, "javaGreeting", "(Ljava/lang/String;)Ljava/lang/String;");
    if (!helper) return nullptr;
    return static_cast<jstring>(env->CallStaticObjectMethod(type, helper, text));
}
extern "C" JNIEXPORT jint JNICALL JNI_OnLoad(JavaVM* vm, void*) {
    JNIEnv* env = nullptr;
    if (vm->GetEnv(reinterpret_cast<void**>(&env), JNI_VERSION_1_6) != JNI_OK) return JNI_ERR;
    auto type = env->FindClass("dev/nativeengine/fixture/Fixture");
    if (!type) return JNI_ERR;
    JNINativeMethod methods[] = {
        {const_cast<char*>("nativeAdd"), const_cast<char*>("(II)I"), reinterpret_cast<void*>(native_add)},
        {const_cast<char*>("nativeTrace"), const_cast<char*>("(I)I"), reinterpret_cast<void*>(native_trace)},
        {const_cast<char*>("nativeInstanceCookie"), const_cast<char*>("()J"), reinterpret_cast<void*>(native_cookie)},
        {const_cast<char*>("nativeRoundTrip"), const_cast<char*>("(Ljava/lang/String;)Ljava/lang/String;"),
         reinterpret_cast<void*>(native_round_trip)}
    };
    auto result = env->RegisterNatives(type, methods, 4);
    env->DeleteLocalRef(type);
    return result == JNI_OK ? JNI_VERSION_1_6 : JNI_ERR;
}

