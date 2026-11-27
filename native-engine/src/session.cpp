#include "native_engine/session.hpp"
#include <algorithm>
#include <dyncall.h>
#include <dlfcn.h>
#include <limits>
#include <memory>
#include <utility>

namespace native_engine {
Error::Error(std::string value, const std::string& detail)
    : std::runtime_error(value + ": " + detail), code(std::move(value)) {}
Kind parse_kind(const std::string& name) {
    if (name == "void") return Kind::Void;
    if (name == "i32") return Kind::I32;
    if (name == "i64") return Kind::I64;
    if (name == "f32") return Kind::F32;
    if (name == "f64") return Kind::F64;
    if (name == "ptr") return Kind::Pointer;
    if (name == "cstr") return Kind::CString;
    throw Error("INVALID_SIGNATURE", "unsupported type: " + name);
}
Session::~Session() { reset_locked(); }
Session::Module& Session::module_locked(std::uint64_t handle) {
    auto entry = modules_.find(handle);
    if (entry == modules_.end()) throw Error("STALE_HANDLE", "unknown module");
    return entry->second;
}
std::vector<std::uint8_t>& Session::buffer_locked(std::uint64_t handle) {
    auto entry = buffers_.find(handle);
    if (entry == buffers_.end()) throw Error("STALE_HANDLE", "unknown buffer");
    return entry->second;
}
std::uint64_t Session::load(const std::string& path) {
    std::lock_guard<std::mutex> lock(mutex_);
    if (path.empty() || path.front() != '/' || path.find('\0') != std::string::npos)
        throw Error("INVALID_ARGUMENT", "library path must be absolute and contain no NUL");
    dlerror();
    void* library = dlopen(path.c_str(), RTLD_NOW | RTLD_LOCAL);
    if (!library) {
        const char* error = dlerror();
        throw Error("LOAD_FAILED", error ? error : "dlopen failed");
    }
    auto handle = next_++;
    try { modules_.emplace(handle, Module{library, path}); }
    catch (...) { dlclose(library); throw; }
    return handle;
}
void Session::unload(std::uint64_t handle) {
    std::lock_guard<std::mutex> lock(mutex_);
    auto& module = module_locked(handle);
    if (dlclose(module.native) != 0) throw Error("UNLOAD_FAILED", "dlclose failed");
    modules_.erase(handle);
}
std::vector<ModuleInfo> Session::modules() {
    std::lock_guard<std::mutex> lock(mutex_);
    std::vector<ModuleInfo> result;
    for (auto& entry : modules_) result.push_back({entry.first, entry.second.path});
    return result;
}
std::uint64_t Session::allocate(std::size_t size) {
    std::lock_guard<std::mutex> lock(mutex_);
    if (!size || size > 16 * 1024 * 1024 || allocated_ + size > 64 * 1024 * 1024)
        throw Error("RESOURCE_LIMIT", "buffer limit exceeded");
    auto handle = next_++;
    buffers_.emplace(handle, std::vector<std::uint8_t>(size));
    allocated_ += size;
    return handle;
}
void Session::release(std::uint64_t handle) {
    std::lock_guard<std::mutex> lock(mutex_);
    allocated_ -= buffer_locked(handle).size();
    buffers_.erase(handle);
}
std::vector<BufferInfo> Session::buffers() {
    std::lock_guard<std::mutex> lock(mutex_);
    std::vector<BufferInfo> result;
    for (auto& entry : buffers_) result.push_back({entry.first, entry.second.size()});
    return result;
}
void Session::write(std::uint64_t handle, std::size_t offset, const std::vector<std::uint8_t>& bytes) {
    std::lock_guard<std::mutex> lock(mutex_);
    auto& buffer = buffer_locked(handle);
    if (offset > buffer.size() || bytes.size() > buffer.size() - offset)
        throw Error("OUT_OF_BOUNDS", "buffer write");
    std::copy(bytes.begin(), bytes.end(), buffer.begin() + offset);
}
std::vector<std::uint8_t> Session::read(std::uint64_t handle, std::size_t offset, std::size_t size) {
    std::lock_guard<std::mutex> lock(mutex_);
    auto& buffer = buffer_locked(handle);
    if (offset > buffer.size() || size > buffer.size() - offset)
        throw Error("OUT_OF_BOUNDS", "buffer read");
    return {buffer.begin() + offset, buffer.begin() + offset + size};
}
std::uintptr_t Session::address(std::uint64_t handle, std::size_t offset) {
    std::lock_guard<std::mutex> lock(mutex_);
    auto& buffer = buffer_locked(handle);
    if (offset >= buffer.size()) throw Error("OUT_OF_BOUNDS", "buffer address");
    return reinterpret_cast<std::uintptr_t>(buffer.data() + offset);
}
bool Session::owns_pointer_locked(std::uintptr_t pointer) const {
    if (pointer == 0) return true;
    for (auto& entry : buffers_) {
        auto start = reinterpret_cast<std::uintptr_t>(entry.second.data());
        if (pointer >= start && pointer - start < entry.second.size()) return true;
    }
    return false;
}
Value Session::call(std::uint64_t handle, const std::string& symbol, Kind result,
                    const std::vector<Value>& arguments) {
    std::lock_guard<std::mutex> lock(mutex_);
    auto& module = module_locked(handle);
    if (symbol.empty() || symbol.find('\0') != std::string::npos || arguments.size() > 64)
        throw Error("INVALID_SIGNATURE", "invalid symbol or argument count");
    if (result == Kind::CString) throw Error("UNSUPPORTED", "use ptr for native string returns");
    dlerror();
    void* function = dlsym(module.native, symbol.c_str());
    const char* error = dlerror();
    if (error || !function) throw Error("SYMBOL_NOT_FOUND", error ? error : symbol);
    return invoke_locked(function, result, arguments);
}
Value Session::call_address(std::uintptr_t function, Kind result, const std::vector<Value>& arguments) {
    std::lock_guard<std::mutex> lock(mutex_);
    if (!function) throw Error("INVALID_SIGNATURE", "null resolved function");
    return invoke_locked(reinterpret_cast<void*>(function), result, arguments);
}
Value Session::invoke_locked(void* function, Kind result, const std::vector<Value>& arguments) {
    if (arguments.size() > 64) throw Error("INVALID_SIGNATURE", "at most 64 arguments");
    if (result == Kind::CString) throw Error("UNSUPPORTED", "use ptr for native string returns");
    std::unique_ptr<DCCallVM, decltype(&dcFree)> vm(dcNewCallVM(16384), &dcFree);
    if (!vm) throw Error("RESOURCE_LIMIT", "dcNewCallVM failed");
    dcMode(vm.get(), DC_CALL_C_DEFAULT);
    dcReset(vm.get());
    for (const auto& value : arguments) {
        switch (value.kind) {
            case Kind::I32:
                if (value.integer < std::numeric_limits<std::int32_t>::min() ||
                    value.integer > std::numeric_limits<std::int32_t>::max())
                    throw Error("INVALID_ARGUMENT", "i32 out of range");
                dcArgInt(vm.get(), static_cast<DCint>(value.integer)); break;
            case Kind::I64: dcArgLongLong(vm.get(), value.integer); break;
            case Kind::F32: dcArgFloat(vm.get(), static_cast<DCfloat>(value.real)); break;
            case Kind::F64: dcArgDouble(vm.get(), value.real); break;
            case Kind::CString:
                if (value.text.find('\0') != std::string::npos)
                    throw Error("INVALID_ARGUMENT", "cstr contains NUL");
                dcArgPointer(vm.get(), const_cast<char*>(value.text.c_str())); break;
            case Kind::Pointer:
                if (!owns_pointer_locked(value.pointer))
                    throw Error("INVALID_ARGUMENT", "ptr must refer to a live session buffer or null");
                dcArgPointer(vm.get(), reinterpret_cast<void*>(value.pointer)); break;
            default: throw Error("INVALID_SIGNATURE", "void is not an argument");
        }
    }
    if (dcGetError(vm.get()) != DC_ERROR_NONE) throw Error("ABI_ERROR", "dyncall setup failed");
    Value value; value.kind = result;
    switch (result) {
        case Kind::Void: dcCallVoid(vm.get(), function); break;
        case Kind::I32: value.integer = dcCallInt(vm.get(), function); break;
        case Kind::I64: value.integer = dcCallLongLong(vm.get(), function); break;
        case Kind::F32: value.real = dcCallFloat(vm.get(), function); break;
        case Kind::F64: value.real = dcCallDouble(vm.get(), function); break;
        case Kind::Pointer: value.pointer = reinterpret_cast<std::uintptr_t>(dcCallPointer(vm.get(), function)); break;
        default: throw Error("INVALID_SIGNATURE", "unsupported return");
    }
    return value;
}
void Session::reset_locked() noexcept {
    for (auto& entry : modules_) dlclose(entry.second.native);
    modules_.clear();
    buffers_.clear();
    allocated_ = 0;
}
void Session::reset() {
    std::lock_guard<std::mutex> lock(mutex_);
    reset_locked();
}
}

