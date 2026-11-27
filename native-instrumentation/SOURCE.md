# Runtime source

This adapter builds the existing checkout at `FRIDA_C_ROOT/subprojects/frida-gum`.
The verified checkout is asmzhang/frida-c commit
`cf1ffd683cd562e945c470a2e0173ebc29bdedb2` (Frida 16.7.19), with the official Android ARM64 SDK.

Gum and GumJS are reused as source; the SDK includes vendored static dependencies.
Java support is the vendored frida-java-bridge 6.3.9 bundled by GumJS.
Original notices and dependency licenses are retained in that checkout, including
`subprojects/frida-gum/COPYING` and each package's own notices under `deps/`.
This adapter does not replace those licenses or claim to rewrite their implementations.
