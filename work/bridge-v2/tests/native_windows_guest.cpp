#include <dlfcn.h>
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>

static void check(bool valid, const char* message) {
    if (valid) return;
    fprintf(stderr, "NBT_WINDOWS_FAIL %s\n", message);
    exit(1);
}

template<typename T> static T symbol(void* lib, const char* name) {
    void* fn = dlsym(lib, name);
    check(fn != 0, name);
    return reinterpret_cast<T>(fn);
}

static void stage(int number) {
    usleep(250000);
    printf("NBT_WINDOWS_STAGE %d\n", number);
    fflush(stdout);
    usleep(550000);
}

int main() {
    setenv("GLBRIDGE_W", "64", 1);
    setenv("GLBRIDGE_H", "32", 1);
    void* lib = dlopen("/boot/lib/libnbtgl.so", RTLD_NOW | RTLD_LOCAL);
    if (!lib) check(false, dlerror());
    typedef unsigned (*One)(void*);
    typedef unsigned (*Two)(void*, void*);
    typedef void* (*Create)(void*, void*, void*, const int*);
    typedef unsigned (*Place)(void*, int, int, int, unsigned);
    void* display = symbol<void* (*)(void*)>(lib, "eglGetDisplay")(0);
    check(display && symbol<unsigned (*)(void*, int*, int*)>(lib, "eglInitialize")(display, 0, 0), "eglInitialize");
    void* config = 0;
    check(symbol<unsigned (*)(void*, const int*, void**, int, int*)>(
        lib, "eglChooseConfig")(display, 0, &config, 1, 0) && config, "eglChooseConfig");
    void* context = symbol<Create>(lib, "eglCreateContext")(display, config, 0, 0);
    void* (*proc)(const char*) = symbol<void* (*)(const char*)>(lib, "eglGetProcAddress");
    void* (*window)(int, int) = reinterpret_cast<void* (*)(int, int)>(proc("nbtCreateWindow"));
    Place place = reinterpret_cast<Place>(proc("nbtPlaceWindow"));
    One close = reinterpret_cast<One>(proc("nbtDestroyWindow"));
    check(window && place && close && context, "window provider");
    Create surface = symbol<Create>(lib, "eglCreateWindowSurface");
    unsigned (*bind)(void*, void*, void*, void*) =
        symbol<unsigned (*)(void*, void*, void*, void*)>(lib, "eglMakeCurrent");
    unsigned (*query)(void*, void*, int, int*) =
        symbol<unsigned (*)(void*, void*, int, int*)>(lib, "eglQuerySurface");
    Two swap = symbol<Two>(lib, "eglSwapBuffers");
    Two destroy = symbol<Two>(lib, "eglDestroySurface");
    int (*error)() = symbol<int (*)()>(lib, "eglGetError");
    void (*clearColor)(float, float, float, float) =
        symbol<void (*)(float, float, float, float)>(lib, "glClearColor");
    void (*clear)(unsigned) = symbol<void (*)(unsigned)>(lib, "glClear");
    void (*enable)(unsigned) = symbol<void (*)(unsigned)>(lib, "glEnable");
    void (*disable)(unsigned) = symbol<void (*)(unsigned)>(lib, "glDisable");
    void (*scissor)(int, int, int, int) = symbol<void (*)(int, int, int, int)>(lib, "glScissor");

    check(!surface(display, config, reinterpret_cast<void*>(0xdeadbeef), 0) && error() == 0x300b,
          "unregistered native pointer");
    void* lower = window(64, 32);
    void* popup = window(12, 8);
    void* a = surface(display, config, lower, 0);
    void* b = surface(display, config, popup, 0);
    check(a && b && a != b, "two distinct EGL surfaces");
    int width = 0;
    check(query(display, b, 0x3057, &width) && width == 12, "query window width");
    check(!query(display, reinterpret_cast<void*>(0xdeadbeef), 0x3057, &width) &&
          error() == 0x300d, "unknown surface");
    check(place(lower, 0, 0, 0, 1) && place(popup, -3, 10, 1, 1), "initial placement");
    check(bind(display, b, b, context), "bind popup");
    clearColor(1, 0, 0, 0.5f);
    clear(0x4000);
    check(swap(display, b), "present popup");
    for (int i = 0; i < 2; ++i) {
        check(bind(display, a, a, context), "bind lower");
        clearColor(0, i, 1 - i, 1);
        clear(0x4000);
        enable(0xc11);
        scissor(24 + 6 * i, 8, 3, 3);
        clearColor(1, 1, 1, 1);
        clear(0x4000);
        disable(0xc11);
        check(swap(display, a), "present lower animation");
        stage(i + 1);
    }

    check(place(popup, 12, 10, 1, 1), "move popup");
    stage(3);
    check(place(popup, 12, 10, -1, 1), "lower popup");
    stage(4);
    check(place(popup, 12, 10, 1, 1), "raise popup");
    stage(5);
    check(place(popup, 12, 10, 1, 0), "hide popup");
    stage(6);
    check(place(popup, 12, 10, 1, 1), "show cached popup");
    stage(7);
    check(destroy(display, b), "destroy popup EGL surface");
    stage(8);
    check(!query(display, b, 0x3057, &width) && error() == 0x300d, "stale surface");
    void* replacement = surface(display, config, popup, 0);
    check(replacement && replacement != b && destroy(display, replacement), "recreate with new surface ID");
    check(close(popup) && !surface(display, config, popup, 0) && error() == 0x300b, "stale native window");
    check(symbol<One>(lib, "eglTerminate")(display), "terminate releases lower window");
    puts("NBT_WINDOWS_PASS");
    fflush(stdout);
    return 0;
}
