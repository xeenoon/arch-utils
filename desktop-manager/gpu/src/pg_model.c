/* Display order for the committed rows.
 *
 * Pure: no Wayland, no GL, no pointer state — the coordinator passes in the
 * pin it read from the interaction layer, so the whole of the "the row under
 * the cursor does not move" rule is one testable function.
 */
#include "pg_model.h"

#include <stddef.h>

const PgRow *pg_model_row(const PgModel *m, int slot)
{
    if (slot < 0 || slot >= m->slots) return NULL;
    const int index = m->order[slot];
    return index >= 0 && index < m->count ? &m->rows[index] : NULL;
}

/* Where the pinned row ended up in the new list, or -1 if it is gone. */
static int index_of(const PgModel *m, int id)
{
    for (int i = 0; i < m->count; i++)
        if (m->rows[i].id == id) return i;
    return -1;
}

void pg_model_arrange(PgModel *m, int pin_id, int pin_slot)
{
    const int pinned = (pin_slot >= 0 && pin_slot < PG_MAX_ROWS)
                     ? index_of(m, pin_id) : -1;
    if (pinned < 0) {
        for (int i = 0; i < m->count; i++) m->order[i] = i;
        m->slots = m->count;
        return;
    }
    /* The pinned row keeps its slot and everything else falls in around it,
       in the order the caller gave. A list that has shrunk past the pin
       leaves the slots between standing empty: the row the pointer is on
       stays where the pointer is, even when it is now the only one down
       there. */
    m->slots = m->count > pin_slot + 1 ? m->count : pin_slot + 1;
    int next = 0;
    for (int slot = 0; slot < m->slots; slot++) {
        if (slot == pin_slot) {
            m->order[slot] = pinned;
            continue;
        }
        if (next == pinned) next++;           /* it is spoken for */
        m->order[slot] = next < m->count ? next++ : PG_GAP;
    }
}
