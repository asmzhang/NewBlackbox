#include "native_engine/session.hpp"
#include <jni.h>
#include <dlfcn.h>
#include <string>
#include <vector>
using namespace native_engine;

namespace {
template<typename R, typename F> R guard(JNIEnv* env, R fallback, F&& action) {
    try { return action(); }
    catch(const std::exception& error) {
        if(!env->ExceptionCheck()) {
            auto type=env->FindClass("java/lang/IllegalStateException");
            if(type) { env->ThrowNew(type,error.what()); env->DeleteLocalRef(type); }
        }
        return fallback;
    }
}
Session& session(jlong handle) {
    if(!handle) throw Error("INVALID_STATE","session is closed");
    return *reinterpret_cast<Session*>(handle);
}
std::string bytes(JNIEnv* env, jbyteArray array) {
    if(!array) throw Error("INVALID_ARGUMENT","null byte array");
    auto size=env->GetArrayLength(array);
    std::string value(static_cast<std::size_t>(size),'\0');
    env->GetByteArrayRegion(array,0,size,reinterpret_cast<jbyte*>(value.data()));
    if(env->ExceptionCheck()) throw Error("INVALID_ARGUMENT","byte array read failed");
    return value;
}
std::string ascii(JNIEnv* env, jstring string) {
    if(!string) throw Error("INVALID_ARGUMENT","null type");
    auto raw=env->GetStringUTFChars(string,nullptr);
    if(!raw) throw Error("RESOURCE_LIMIT","string allocation");
    std::string value(raw);
    env->ReleaseStringUTFChars(string,raw);
    return value;
}
}

extern "C" JNIEXPORT jlong JNICALL
Java_dev_nativeengine_NativeSession_nativeCreate(JNIEnv* env,jclass) {
    return guard<jlong>(env,0,[]{return reinterpret_cast<jlong>(new Session);});
}
extern "C" JNIEXPORT jstring JNICALL
Java_dev_nativeengine_NativeSession_nativeLibraryPath(JNIEnv* env,jclass) {
    return guard<jstring>(env,nullptr,[&] {
        Dl_info info{};
        if(!dladdr(reinterpret_cast<void*>(&Java_dev_nativeengine_NativeSession_nativeLibraryPath), &info)
            || !info.dli_fname) throw Error("LOAD_FAILED","cannot locate engine JNI library");
        return env->NewStringUTF(info.dli_fname);
    });
}
extern "C" JNIEXPORT void JNICALL
Java_dev_nativeengine_NativeSession_nativeClose(JNIEnv*,jclass,jlong handle) {
    delete reinterpret_cast<Session*>(handle);
}
extern "C" JNIEXPORT jlong JNICALL
Java_dev_nativeengine_NativeSession_nativeLoad(JNIEnv* env,jclass,jlong handle,jbyteArray path) {
    return guard<jlong>(env,0,[&]{return static_cast<jlong>(session(handle).load(bytes(env,path)));});
}
extern "C" JNIEXPORT void JNICALL
Java_dev_nativeengine_NativeSession_nativeUnload(JNIEnv* env,jclass,jlong handle,jlong module) {
    guard<int>(env,0,[&]{session(handle).unload(module);return 1;});
}
extern "C" JNIEXPORT void JNICALL
Java_dev_nativeengine_NativeSession_nativeReset(JNIEnv* env,jclass,jlong handle) {
    guard<int>(env,0,[&]{session(handle).reset();return 1;});
}
extern "C" JNIEXPORT jint JNICALL
Java_dev_nativeengine_NativeSession_nativeModuleCount(JNIEnv* env,jclass,jlong handle) {
    return guard<jint>(env,0,[&]{return static_cast<jint>(session(handle).modules().size());});
}
extern "C" JNIEXPORT jobject JNICALL
Java_dev_nativeengine_NativeSession_nativeCall(JNIEnv* env,jclass,jlong handle,jlong module,
    jbyteArray symbol,jlong address,jstring result,jobjectArray types,jobjectArray values) {
    return guard<jobject>(env,nullptr,[&]() -> jobject {
        if(!types || !values) throw Error("INVALID_ARGUMENT","null argument array");
        auto count=env->GetArrayLength(types);
        if(count!=env->GetArrayLength(values) || count>64)
            throw Error("INVALID_SIGNATURE","invalid argument count");
        auto number=env->FindClass("java/lang/Number");
        auto byte_array=env->FindClass("[B");
        auto as_long=env->GetMethodID(number,"longValue","()J");
        auto as_double=env->GetMethodID(number,"doubleValue","()D");
        std::vector<Value> arguments;
        arguments.reserve(count);
        for(jsize i=0;i<count;++i) {
            auto type=static_cast<jstring>(env->GetObjectArrayElement(types,i));
            auto object=env->GetObjectArrayElement(values,i);
            Value value; value.kind=parse_kind(ascii(env,type));
            if(value.kind==Kind::CString) {
                if(!object || !env->IsInstanceOf(object,byte_array))
                    throw Error("INVALID_ARGUMENT","cstr requires UTF-8 bytes");
                value.text=bytes(env,static_cast<jbyteArray>(object));
            } else {
                if(!object || !env->IsInstanceOf(object,number))
                    throw Error("INVALID_ARGUMENT","numeric argument required");
                if(value.kind==Kind::F32 || value.kind==Kind::F64)
                    value.real=env->CallDoubleMethod(object,as_double);
                else {
                    value.integer=env->CallLongMethod(object,as_long);
                    value.pointer=static_cast<std::uintptr_t>(value.integer);
                }
            }
            if(env->ExceptionCheck()) throw Error("INVALID_ARGUMENT","argument conversion failed");
            arguments.push_back(std::move(value));
            env->DeleteLocalRef(type);
            env->DeleteLocalRef(object);
        }
        env->DeleteLocalRef(number);
        env->DeleteLocalRef(byte_array);
        auto returned = address != 0
            ? session(handle).call_address(static_cast<std::uintptr_t>(address), parse_kind(ascii(env,result)), arguments)
            : session(handle).call(module,bytes(env,symbol),parse_kind(ascii(env,result)),arguments);
        if(returned.kind==Kind::Void) return nullptr;
        if(returned.kind==Kind::F32 || returned.kind==Kind::F64) {
            auto type=env->FindClass("java/lang/Double");
            auto method=env->GetStaticMethodID(type,"valueOf","(D)Ljava/lang/Double;");
            auto boxed=env->CallStaticObjectMethod(type,method,returned.real);
            env->DeleteLocalRef(type);
            return boxed;
        }
        auto type=env->FindClass("java/lang/Long");
        auto method=env->GetStaticMethodID(type,"valueOf","(J)Ljava/lang/Long;");
        jlong value=returned.kind==Kind::Pointer ? static_cast<jlong>(returned.pointer) : returned.integer;
        auto boxed=env->CallStaticObjectMethod(type,method,value);
        env->DeleteLocalRef(type);
        return boxed;
    });
}

