/* The list the popup displays. Deliberately tiny: the caller owns the real
   data and hands over flat rows, so this never grows into a widget tree.
 */
#ifndef PG_MODEL_H
#define PG_MODEL_H

#define PG_MAX_ROWS 512

/* A row is a title over a subtitle, up to two right-aligned columns and up
   to two action buttons. processes fills all of it; bluetooth/wifi leave the
   numeric columns empty and vary the buttons' labels and style per row. */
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
    /* A second button, drawn immediately left of the first, and empty on
       rows that offer only one action -- bluetooth puts "Forget" beside
       "Reconnect". PG_ACTION_OFF disables both: a row mid-action offers
       nothing, whichever button started it. */
    char action2[24];
    int  id;                   /* pid, or the caller's own row id */
    int  alt_id;               /* clicked id for action2, so one callback
                                  still distinguishes the two buttons */
    unsigned flags;
} PgRow;

/* A display slot holding no row: the list shrank past a pinned row, and
   the slots it used to sit below are left standing empty rather than
   dragging that row up from under the pointer. */
#define PG_GAP (-1)

typedef struct {
    PgRow rows[PG_MAX_ROWS];
    int   count;                  /* rows as the caller committed them */
    /* Display slot -> index into rows, or PG_GAP. The caller's order is
       the truth; this is that order after the pinned row has been put
       back where the pointer found it. */
    int   order[PG_MAX_ROWS];
    int   slots;
} PgModel;

/* Lay the committed rows out for display, holding the row whose id is
   `pin_id` at slot `pin_slot`. A pin_slot of -1, or an id no longer in the
   list, gives the caller's order back unchanged. */
void pg_model_arrange(PgModel *m, int pin_id, int pin_slot);

/* The row shown in a display slot, or NULL for a gap or past the end. */
const PgRow *pg_model_row(const PgModel *m, int slot);

#endif /* PG_MODEL_H */
