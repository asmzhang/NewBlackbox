#include <jni.h>
#include <array>
#include <chrono>
#include <condition_variable>
#include <mutex>

namespace {
struct Gate {
    std::mutex mutex;
    std::condition_variable released;
    int entered = 0;
    int finished = 0;
    bool open = false;
};
std::array<Gate, 32> gates;
bool valid(int id) { return id >= 0 && id < static_cast<int>(gates.size()); }
}

extern "C" {
int fixture_gate_reset(int id) {
    if (!valid(id)) return -1;
    Gate &gate = gates[id];
    std::lock_guard<std::mutex> lock(gate.mutex);
    if (gate.entered != gate.finished) return -2;
    gate.entered = gate.finished = 0; gate.open = false;
    return 0;
}
int fixture_gate_state(int id) {
    if (!valid(id)) return -1;
    Gate &gate = gates[id];
    std::lock_guard<std::mutex> lock(gate.mutex);
    return gate.entered | (gate.finished << 8) | (gate.open ? 65536 : 0);
}
int fixture_gate_release(int id) {
    if (!valid(id)) return -1;
    Gate &gate = gates[id];
    std::lock_guard<std::mutex> lock(gate.mutex);
    gate.open = true; gate.released.notify_all();
    return 0;
}
__attribute__((noinline)) int fixture_gate_wait(int id, int maximum_ms) {
    if (!valid(id) || maximum_ms < 1 || maximum_ms > 30000) return -1;
    Gate &gate = gates[id];
    std::unique_lock<std::mutex> lock(gate.mutex);
    gate.entered++;
    bool opened = gate.released.wait_for(lock, std::chrono::milliseconds(maximum_ms), [&gate] { return gate.open; });
    gate.finished++;
    return opened ? 1000 + id : -1000 - id;
}
JNIEXPORT jint JNICALL Java_dev_nativeengine_fixture_AsyncFixture_nativeGate(JNIEnv *, jclass, jint id, jint maximum_ms) {
    return fixture_gate_wait(id, maximum_ms);
}
JNIEXPORT jint JNICALL Java_dev_nativeengine_fixture_AsyncFixture_nativeState(JNIEnv *, jclass, jint id) {
    return fixture_gate_state(id);
}
JNIEXPORT jint JNICALL Java_dev_nativeengine_fixture_AsyncFixture_nativeReset(JNIEnv *, jclass, jint id) {
    return fixture_gate_reset(id);
}
JNIEXPORT jint JNICALL Java_dev_nativeengine_fixture_AsyncFixture_nativeRelease(JNIEnv *, jclass, jint id) {
    return fixture_gate_release(id);
}
}
