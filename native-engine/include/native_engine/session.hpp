#pragma once
#include <cstdint>
#include <map>
#include <mutex>
#include <stdexcept>
#include <string>
#include <vector>

namespace native_engine {
enum class Kind { Void, I32, I64, F32, F64, Pointer, CString };
Kind parse_kind(const std::string& name);
struct Value {
    Kind kind = Kind::Void;
    std::int64_t integer = 0;
    double real = 0;
    std::uintptr_t pointer = 0;
    std::string text;
};
class Error : public std::runtime_error {
public:
    std::string code;
    Error(std::string code, const std::string& detail);
};
struct ModuleInfo { std::uint64_t handle; std::string path; };
struct BufferInfo { std::uint64_t handle; std::size_t size; };
class Session {
public:
    Session() = default;
    ~Session();
    Session(const Session&) = delete;
    Session& operator=(const Session&) = delete;
    std::uint64_t load(const std::string& path);
    void unload(std::uint64_t module);
    std::vector<ModuleInfo> modules();
    std::uint64_t allocate(std::size_t size);
    void release(std::uint64_t buffer);
    std::vector<BufferInfo> buffers();
    void write(std::uint64_t buffer, std::size_t offset, const std::vector<std::uint8_t>& bytes);
    std::vector<std::uint8_t> read(std::uint64_t buffer, std::size_t offset, std::size_t size);
    std::uintptr_t address(std::uint64_t buffer, std::size_t offset);
    Value call(std::uint64_t module, const std::string& symbol, Kind result,
               const std::vector<Value>& arguments);
    Value call_address(std::uintptr_t function, Kind result, const std::vector<Value>& arguments);
    void reset();
private:
    struct Module { void* native; std::string path; };
    std::mutex mutex_;
    std::map<std::uint64_t, Module> modules_;
    std::map<std::uint64_t, std::vector<std::uint8_t>> buffers_;
    std::uint64_t next_ = 1;
    std::size_t allocated_ = 0;
    Module& module_locked(std::uint64_t handle);
    std::vector<std::uint8_t>& buffer_locked(std::uint64_t handle);
    bool owns_pointer_locked(std::uintptr_t pointer) const;
    Value invoke_locked(void* function, Kind result, const std::vector<Value>& arguments);
    void reset_locked() noexcept;
};
}

