package dev.nativeengine.fixture;

public final class Fixture {
    static { System.loadLibrary("engine_fixture"); }
    private Fixture() {}
    public static native int nativeAdd(int left, int right);
    public static native int nativeTrace(int rounds);
    public static native long nativeInstanceCookie();
    public static int javaValue(int input) { return input + 1; }
    public static native String nativeRoundTrip(String text);
    public static String javaGreeting(String text) { return "hello, " + text; }
}
