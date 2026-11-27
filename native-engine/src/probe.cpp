#include <cstdint>
#include <unistd.h>
static int initialized = 0;
__attribute__((constructor)) static void initialize() { initialized = 1; }
extern "C" {
int engine_probe_initialized() { return initialized; }
int engine_probe_add(int left, int right) { return left + right; }
int engine_probe_pid() { return static_cast<int>(getpid()); }
double engine_probe_mix(int left, double value, float scale, std::int64_t tail) {
    return left + value * scale + static_cast<double>(tail);
}
}

