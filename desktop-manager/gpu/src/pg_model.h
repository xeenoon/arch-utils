/* The list the popup displays. Deliberately tiny: the caller owns the real
   data and hands over flat rows, so this never grows into a widget tree.
 */
#ifndef PG_MODEL_H
#define PG_MODEL_H

#define PG_MAX_ROWS 512

/* A row is a title over a subtitle, up to two right-aligned columns and one
   action button. processes fills all of it; bluetooth/wifi leave the numeric
   columns empty and vary the button's label and style per row. */
enum {
    PG_SUB_ACCENT = 1u << 0,   /* subtitle in the accent colour */
    PG_ACTION_OFF = 1u << 1,   /* button drawn disabled, not clickable */
    PG_ACTION_ALT = 1u << 2,   /* button in the "connected" style */
    PG_VALUE_BUSY = 1u << 3,
    PG_VALUE_HOT  = 1u << 4,
};

typedef struct {
    char title[64];
    char subtitle[96];
    char value[32];
    char meta[32];
    char action[24];
    int  id;                   /* pid, or the caller's own row id */
    unsigned flags;
} PgRow;

typedef struct {
    PgRow rows[PG_MAX_ROWS];
    int   count;
} PgModel;

#endif /* PG_MODEL_H */
