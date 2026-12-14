#ifndef NBT_WINDOW_PROTOCOL_H
#define NBT_WINDOW_PROTOCOL_H

/* The window extension leaves the original PID prefix and EGL pbuffer records unchanged. */
#define NBT_WINDOW_QUERY 0x4e425457u
#define NBT_WINDOW_VERSION 1u
#define NBT_WINDOW_LIMIT 8
#define NBT_WINDOW_DIM_MAX 2048
#define NBT_WINDOW_POS_LIMIT 8192

enum {
    NBT_WINDOW_CREATE = 201,   /* id, width, height; initially hidden */
    NBT_WINDOW_SELECT,         /* id, or 0 for the legacy pbuffer; prefix only */
    NBT_WINDOW_PRESENT,        /* id */
    NBT_WINDOW_PLACE,          /* id, x, y, z, visible; clipped, larger z is above */
    NBT_WINDOW_DESTROY         /* id */
};

/* All commands except SELECT reply with one u32, 1 on success. */
#endif
