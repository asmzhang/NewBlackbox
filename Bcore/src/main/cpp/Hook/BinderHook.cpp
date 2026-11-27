



#include "BinderHook.h"
#include <IO.h>
#include <BoxCore.h>
#include "UnixFileSystemHook.h"
#import "JniHook/JniHook.h"



HOOK_JNI(jint, getCallingUid, JNIEnv *env, jobject obj) {
    int orig = orig_getCallingUid(env, obj);
    return BoxCore::getCallingUid(env, orig);
}


void BinderHook::init(JNIEnv *env) {
    const char *clazz = "android/os/Binder";
    JniHook::HookJniFun(env, clazz, "getCallingUid", "()I", (void *) new_getCallingUid,
                        (void **) (&orig_getCallingUid), true);
}

jint BinderHook::getRealCallingUid(JNIEnv *env) {
    jclass type = env->FindClass("android/os/Binder");
    if (type == nullptr) return -1;
    jint result;
    if (orig_getCallingUid != nullptr) result = orig_getCallingUid(env, type);
    else {
        jmethodID method = env->GetStaticMethodID(type, "getCallingUid", "()I");
        result = method != nullptr ? env->CallStaticIntMethod(type, method) : -1;
    }
    env->DeleteLocalRef(type);
    return result;
}
