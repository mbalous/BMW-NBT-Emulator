/* © 2026 davisod & JEtsKi
 * libnbtgl (bridge v2, guest): legacy pbuffer and emulator-owned EGL window surfaces.
 */
#include "nbt_guest.h"
#include "gl_types.h"
#include "../window_protocol.h"

#define ONE ((void *)1)

static volatile uint32_t g_frames;
static volatile int g_window_owner;
static uint32_t g_next_window;
static int g_window_version;

typedef struct {
    uint32_t id, surface;
    int w, h;
} guest_window;

static guest_window g_windows[NBT_WINDOW_LIMIT];

static void set_error(EGLint e) { nbt_self()->egl_error = e; }

static int owns_windows(void)
{
    return nbt_self()->window_provider;
}

static void *window_handle(uint32_t id, int surface)
{
    return (void *)(uintptr_t)(2u * id + (uint32_t)surface);
}

static guest_window *find_window(void *handle, int surface)
{
    if (!owns_windows()) return NULL;
    for (unsigned i = 0; i < NBT_WINDOW_LIMIT; ++i) {
        guest_window *w = &g_windows[i];
        uint32_t id = surface ? w->surface : w->id;
        if (id && window_handle(id, surface) == handle)
            return w;
    }
    return NULL;
}

static int window_call(uint32_t op, const uint32_t *args, unsigned count)
{
    nbt_thread *t = nbt_self();
    uint32_t ack = 0;
    nbt_rec_begin(t, op, count * 4);
    for (unsigned i = 0; i < count; ++i) nbt_rec_u32(t, args[i]);
    return nbt_rec_call(t, &ack, 4, NULL, 0) && ack == 1;
}

static int host_supports_windows(void)
{
    if (!g_window_version) {
        nbt_thread *t = nbt_self();
        uint32_t values[16] = {0};
        nbt_rec_begin(t, 104, 4);
        nbt_rec_u32(t, NBT_WINDOW_QUERY);
        g_window_version = -1;
        if (nbt_rec_call(t, values, sizeof values, NULL, 0)) {
            if (values[0] == NBT_WINDOW_VERSION) g_window_version = 1;
            else {
                /* Older renderers forward this private query to GLES. Clear its INVALID_ENUM. */
                uint32_t error;
                nbt_rec_begin(t, 105, 0);
                (void)nbt_rec_call(t, &error, 4, NULL, 0);
            }
        }
    }
    return g_window_version == 1;
}

void *nbtCreateWindow(int width, int height)
{
    if (width <= 0 || height <= 0 || width > NBT_WINDOW_DIM_MAX || height > NBT_WINDOW_DIM_MAX) {
        set_error(0x300C); /* EGL_BAD_PARAMETER */
        return NULL;
    }
    if (!owns_windows()) {
        if (!__sync_bool_compare_and_swap(&g_window_owner, 0, 1)) {
            set_error(0x3002); /* EGL_BAD_ACCESS */
            return NULL;
        }
        nbt_self()->window_provider = 1;
    }
    for (unsigned i = 0; i < NBT_WINDOW_LIMIT && g_next_window < 0x7fffffffu; ++i) {
        guest_window *w = &g_windows[i];
        if (w->id) continue;
        w->id = ++g_next_window;
        w->w = width;
        w->h = height;
        return window_handle(w->id, 0);
    }
    set_error(0x3003); /* EGL_BAD_ALLOC */
    return NULL;
}

uint32_t nbtPlaceWindow(void *window, int x, int y, int z, uint32_t visible)
{
    guest_window *w = find_window(window, 0);
    if (!w || !w->surface) { set_error(0x300B); return 0; }
    if (x < -NBT_WINDOW_POS_LIMIT || x > NBT_WINDOW_POS_LIMIT ||
        y < -NBT_WINDOW_POS_LIMIT || y > NBT_WINDOW_POS_LIMIT || visible > 1) {
        set_error(0x300C);
        return 0;
    }
    uint32_t args[] = {w->surface, (uint32_t)x, (uint32_t)y, (uint32_t)z, visible};
    if (!window_call(NBT_WINDOW_PLACE, args, 5)) { set_error(0x300B); return 0; }
    return 1;
}

uint32_t nbtDestroyWindow(void *window)
{
    guest_window *w = find_window(window, 0);
    if (!w) { set_error(0x300B); return 0; }
    if (w->surface) { set_error(0x3002); return 0; }
    w->id = 0;
    return 1;
}

static void surface_size(EGLint *w, EGLint *h)
{
    const char *sw = getenv("GLBRIDGE_W");
    const char *sh = getenv("GLBRIDGE_H");
    int iw = sw ? atoi(sw) : 0;
    int ih = sh ? atoi(sh) : 0;
    *w = iw > 0 ? iw : 800;
    *h = ih > 0 ? ih : 480;
}

NBT_API EGLDisplay eglGetDisplay(EGLNativeDisplayType d) { (void)d; return ONE; }
NBT_API EGLDisplay eglGetPlatformDisplay(EGLenum p, void *n, const EGLAttrib *a) { (void)p; (void)n; (void)a; return ONE; }

NBT_API EGLBoolean eglInitialize(EGLDisplay dpy, EGLint *major, EGLint *minor)
{
    (void)dpy;
    if (major) *major = 1;
    if (minor) *minor = 4;
    EGLint w, h;
    surface_size(&w, &h);
    nbt_send_simple(1, 2, (uint32_t)w, (uint32_t)h);
    return 1;
}

NBT_API EGLBoolean eglGetConfigs(EGLDisplay dpy, EGLConfig *configs, EGLint size, EGLint *num)
{
    (void)dpy;
    if (configs && size > 0) configs[0] = ONE;
    if (num) *num = 1;
    return 1;
}

NBT_API EGLBoolean eglChooseConfig(EGLDisplay dpy, const EGLint *attrs, EGLConfig *configs, EGLint size, EGLint *num)
{
    (void)attrs;
    return eglGetConfigs(dpy, configs, size, num);
}

NBT_API EGLBoolean eglGetConfigAttrib(EGLDisplay dpy, EGLConfig cfg, EGLint attr, EGLint *value)
{
    (void)dpy; (void)cfg;
    EGLint v = 0;
    switch (attr) {
    case 0x3021: case 0x3022: case 0x3023: case 0x3024: v = 8; break;
    case 0x3020: v = 32; break;
    case 0x3025: v = 24; break;
    case 0x3026: v = 8; break;
    case 0x3028: v = 1; break;
    case 0x302E: v = 1; break;
    case 0x302F: v = 0; break;
    case 0x3033: v = 5; break; /* EGL_PBUFFER_BIT | EGL_WINDOW_BIT */
    case 0x3040: v = 0x44; break;
    case 0x3042: v = 0x44; break;
    case 0x303F: v = 0x308E; break;
    case 0x3027: v = 0x3038; break;
    default: v = 0; break;
    }
    if (value) *value = v;
    return 1;
}

NBT_API EGLSurface eglCreateWindowSurface(EGLDisplay dpy, EGLConfig cfg, EGLNativeWindowType win, const EGLint *attrs)
{
    if (dpy != ONE) { set_error(0x3008); return NULL; }
    guest_window *w = find_window(win, 0);
    if (!w) { set_error(0x300B); return NULL; }
    if (cfg != ONE) { set_error(0x3005); return NULL; }
    if (attrs && *attrs != 0x3038) { set_error(0x3004); return NULL; }
    if (w->surface || g_next_window == 0x7fffffffu) { set_error(0x3003); return NULL; }
    if (!host_supports_windows()) { set_error(0x3009); return NULL; }
    uint32_t id = ++g_next_window;
    uint32_t args[] = {id, (uint32_t)w->w, (uint32_t)w->h};
    if (!window_call(NBT_WINDOW_CREATE, args, 3)) { set_error(0x3003); return NULL; }
    w->surface = id;
    return window_handle(id, 1);
}

NBT_API EGLSurface eglCreatePbufferSurface(EGLDisplay dpy, EGLConfig cfg, const EGLint *attrs) { (void)dpy; (void)cfg; (void)attrs; return ONE; }
NBT_API EGLContext eglCreateContext(EGLDisplay dpy, EGLConfig cfg, EGLContext share, const EGLint *attrs) { (void)dpy; (void)cfg; (void)share; (void)attrs; return ONE; }

NBT_API EGLBoolean eglMakeCurrent(EGLDisplay dpy, EGLSurface d, EGLSurface r, EGLContext c)
{
    if ((uintptr_t)d > 1 || (uintptr_t)r > 1) {
        guest_window *w = find_window(d, 1);
        if (dpy != ONE) { set_error(0x3008); return 0; }
        if (!w) { set_error(0x300D); return 0; }
        if (d != r || c != ONE) { set_error(0x3009); return 0; }
        nbt_self()->window_surface = w->surface;
    } else {
        nbt_self()->window_surface = 0;
    }
    nbt_flush_if_ready();
    return 1;
}

NBT_API EGLBoolean eglQuerySurface(EGLDisplay dpy, EGLSurface surf, EGLint attr, EGLint *value)
{
    (void)dpy;
    EGLint w, h;
    surface_size(&w, &h);
    if ((uintptr_t)surf > 1) {
        guest_window *window = find_window(surf, 1);
        if (dpy != ONE) { set_error(0x3008); return 0; }
        if (!window) { set_error(0x300D); return 0; }
        if (!value) { set_error(0x300C); return 0; }
        if (attr != 0x3057 && attr != 0x3056) { set_error(0x3004); return 0; }
        w = window->w;
        h = window->h;
    }
    EGLint v = 0;
    if (attr == 0x3057) v = w;
    else if (attr == 0x3056) v = h;
    if (value) *value = v;
    return 1;
}

NBT_API EGLBoolean eglSwapBuffers(EGLDisplay dpy, EGLSurface surf)
{
    if ((uintptr_t)surf > 1) {
        guest_window *w = find_window(surf, 1);
        if (dpy != ONE) { set_error(0x3008); return 0; }
        if (!w) { set_error(0x300D); return 0; }
        if (nbt_self()->window_surface != w->surface) { set_error(0x3002); return 0; }
        if (!window_call(NBT_WINDOW_PRESENT, &w->surface, 1)) { set_error(0x300D); return 0; }
        return 1;
    }
    if (nbt_self()->window_surface) { set_error(0x300D); return 0; }
#ifdef NBT_EXPERIMENTAL_NATIVE
    nbt_sports_tick();
#endif
    nbt_send_simple(5, 0);
    uint32_t n = __sync_add_and_fetch(&g_frames, 1u);
    if (n <= 3 || n % 30 == 0) {
        if (n == 1)
            NBT_LOG("NBT_VFAST_PERF_CONFIG loops_per_sleep=65536 timeout_iterations=800000000 profile=WHPX_ONLY\n");
        uint64_t ns = 0;
        int rc = ClockTime(QNX_CLOCK_REALTIME, (const uint64_t *)0, &ns);
        NBT_LOG("NBT_VFAST_PERF_FRAME frame=%u qnx_realtime_ns=%llu clock_rc=%d\n", n, (unsigned long long)ns, rc);
        nbt_virtio_print_perf(n);
    }
    return 1;
}

NBT_API EGLBoolean eglSwapInterval(EGLDisplay dpy, EGLint i) { (void)dpy; (void)i; return 1; }

NBT_API EGLint eglGetError(void)
{
    nbt_thread *t = nbt_self();
    EGLint e = t->egl_error;
    t->egl_error = 0;
    return e ? e : 0x3000;
}

NBT_API EGLBoolean eglTerminate(EGLDisplay dpy)
{
    if (owns_windows()) {
        if (dpy != ONE) { set_error(0x3008); return 0; }
        nbt_self()->window_surface = 0;
        for (unsigned i = 0; i < NBT_WINDOW_LIMIT; ++i) {
            guest_window *w = &g_windows[i];
            if (w->surface && !window_call(NBT_WINDOW_DESTROY, &w->surface, 1)) {
                set_error(0x300D);
                return 0;
            }
            memset(w, 0, sizeof *w);
        }
        nbt_self()->window_provider = 0;
        __sync_lock_release(&g_window_owner);
    }
    nbt_flush_if_ready();
    return 1;
}
NBT_API EGLBoolean eglReleaseThread(void) { nbt_self()->window_surface = 0; nbt_flush_if_ready(); return 1; }
NBT_API EGLBoolean eglWaitGL(void) { nbt_flush_if_ready(); return 1; }
NBT_API EGLBoolean eglWaitNative(EGLint engine) { (void)engine; nbt_flush_if_ready(); return 1; }
NBT_API EGLBoolean eglDestroySurface(EGLDisplay dpy, EGLSurface s)
{
    if ((uintptr_t)s > 1) {
        guest_window *w = find_window(s, 1);
        if (dpy != ONE) { set_error(0x3008); return 0; }
        if (!w) { set_error(0x300D); return 0; }
        if (nbt_self()->window_surface == w->surface) { set_error(0x3002); return 0; }
        if (!window_call(NBT_WINDOW_DESTROY, &w->surface, 1)) { set_error(0x300D); return 0; }
        w->surface = 0;
        return 1;
    }
    nbt_flush_if_ready();
    return 1;
}
NBT_API EGLBoolean eglDestroyContext(EGLDisplay dpy, EGLContext c) { (void)dpy; (void)c; nbt_flush_if_ready(); return 1; }

NBT_API EGLBoolean eglBindAPI(EGLenum api)
{
    if (api == 0x30A0) return 1;
    set_error(0x300C);
    return 0;
}

NBT_API EGLenum eglQueryAPI(void) { return 0x30A0; }

NBT_API EGLBoolean eglQueryContext(EGLDisplay dpy, EGLContext ctx, EGLint attr, EGLint *value)
{
    if (!dpy || !ctx || !value) { set_error(0x3006); return 0; }
    switch (attr) {
    case 0x3028: *value = 1; return 1;
    case 0x3097: *value = 0x30A0; return 1;
    case 0x3098: *value = 2; return 1;
    case 0x3086: *value = 0x3084; return 1;
    default: set_error(0x3004); return 0;
    }
}

NBT_API EGLBoolean eglSurfaceAttrib(EGLDisplay dpy, EGLSurface surf, EGLint attr, EGLint value)
{
    if (!dpy || !surf) { set_error(0x300D); return 0; }
    if (attr == 0x3093 && value == 0x3095) return 1;
    set_error(0x3004);
    return 0;
}

NBT_API EGLBoolean eglWaitClient(void) { nbt_gl_finish_internal(); return 1; }
NBT_API EGLBoolean eglBindTexImage(EGLDisplay d, EGLSurface s, EGLint b) { (void)d; (void)s; (void)b; set_error(0x3009); return 0; }
NBT_API EGLBoolean eglReleaseTexImage(EGLDisplay d, EGLSurface s, EGLint b) { (void)d; (void)s; (void)b; set_error(0x3009); return 0; }
NBT_API EGLBoolean eglCopyBuffers(EGLDisplay d, EGLSurface s, EGLNativePixmapType p) { (void)d; (void)s; (void)p; set_error(0x300A); return 0; }

NBT_API EGLSurface eglCreatePixmapSurface(EGLDisplay d, EGLConfig c, EGLNativePixmapType p, const EGLint *a)
{
    (void)d; (void)c; (void)p; (void)a;
    set_error(0x300A);
    return (EGLSurface)0;
}

NBT_API EGLSurface eglCreatePbufferFromClientBuffer(EGLDisplay d, EGLenum t, EGLClientBuffer b, EGLConfig c, const EGLint *a)
{
    (void)d; (void)t; (void)b; (void)c; (void)a;
    set_error(0x3009);
    return (EGLSurface)0;
}

NBT_API const char *eglQueryString(EGLDisplay dpy, EGLint name)
{
    (void)dpy;
    if (name == 0x3055) return "EGL_KHR_image EGL_KHR_image_base EGL_NV_system_time ";
    return "glshim-fwd";
}

NBT_API EGLuint64NV eglGetSystemTimeFrequencyNV(void) { return 1000000000ull; }

NBT_API EGLuint64NV eglGetSystemTimeNV(void)
{
    uint64_t ns = 0;
    if (ClockTime(QNX_CLOCK_MONOTONIC, (const uint64_t *)0, &ns) == -1) abort();
    return ns;
}

NBT_API EGLDisplay eglGetCurrentDisplay(void) { return ONE; }
NBT_API EGLContext eglGetCurrentContext(void) { return ONE; }
NBT_API EGLSurface eglGetCurrentSurface(EGLint which)
{
    (void)which;
    uint32_t id = nbt_self()->window_surface;
    return id ? window_handle(id, 1) : ONE;
}

NBT_API EGLImageKHR eglCreateImageKHR(EGLDisplay d, EGLContext c, EGLenum t, EGLClientBuffer b, const EGLint *a)
{
    (void)d; (void)c; (void)t; (void)b; (void)a;
    set_error(0x300C);
    return (EGLImageKHR)0;
}

NBT_API EGLBoolean eglDestroyImageKHR(EGLDisplay d, EGLImageKHR i) { (void)d; (void)i; set_error(0x300C); return 0; }

NBT_API void NvEglRegClientApi(unsigned api, void *unused) { (void)api; (void)unused; }
