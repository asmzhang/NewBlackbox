/* Compiled by GumJS CModule. State and samples are owned by this script. */
#include <gum/gumstalker.h>
#include <gum/gumspinlock.h>
#include <glib.h>

#define SAMPLE_CAPACITY 128
#define OUTSIDE_BLOCK_BUDGET 128
#define OUTSIDE_SAMPLE_CAPACITY 32

typedef struct {
  GumSpinlock lock;
  guint active;
  guint reason;
  guint observed;
  guint target;
  guint outside;
  guint sample_count;
  guint max_blocks;
  guint max_samples;
  guint delivered;
  guintptr base;
  guint64 size;
  gint64 started_us;
  gint64 deadline_us;
  gint64 finished_us;
  guint outside_unique;
  guint outside_overflow;
  guint before_target;
  guint since_last_target;
  guint first_target_order;
  guint last_target_order;
  gpointer starts[SAMPLE_CAPACITY];
  gpointer ends[SAMPLE_CAPACITY];
  gpointer outside_starts[OUTSIDE_SAMPLE_CAPACITY];
  gpointer outside_ends[OUTSIDE_SAMPLE_CAPACITY];
  guint outside_hits[OUTSIDE_SAMPLE_CAPACITY];
  guint outside_first[OUTSIDE_SAMPLE_CAPACITY];
  guint outside_last[OUTSIDE_SAMPLE_CAPACITY];
} TraceState;

extern TraceState state;
extern void notify_limit(guint reason);

guint state_size(void) { return sizeof(TraceState); }

void configure(gpointer base, guint64 size, guint blocks, guint samples) {
  gum_spinlock_init(&state.lock);
  state.base = (guintptr) base;
  state.size = size;
  state.max_blocks = blocks;
  state.max_samples = MIN(samples, SAMPLE_CAPACITY);
}

void begin(guint64 budget_us) {
  gum_spinlock_acquire(&state.lock);
  state.started_us = g_get_monotonic_time();
  state.deadline_us = state.started_us + budget_us;
  state.active = 1;
  gum_spinlock_release(&state.lock);
}

/* Reasons: 1=return, 2=target blocks, 3=time, 4=manual/window/remove/error, 5=outside blocks. */
void finish(guint reason) {
  gum_spinlock_acquire(&state.lock);
  if (state.active) {
    state.active = 0;
    state.reason = reason;
    state.finished_us = g_get_monotonic_time();
  }
  gum_spinlock_release(&state.lock);
}

void process(const GumEvent *event, GumCpuContext *context, gpointer data) {
  guint notify = 0;
  gint64 now;
  guintptr start, end;
  if (event->type != GUM_BLOCK) return;
  now = g_get_monotonic_time();
  start = (guintptr) event->block.start;
  end = (guintptr) event->block.end;
  gum_spinlock_acquire(&state.lock);
  state.delivered++;
  if (state.active) {
    state.observed++;
    if (start >= state.base && start < state.base + state.size &&
        end >= start && end <= state.base + state.size) {
      state.target++;
      if (state.first_target_order == 0) state.first_target_order = state.observed;
      state.last_target_order = state.observed;
      state.since_last_target = 0;
      if (state.sample_count < state.max_samples) {
        guint i = state.sample_count++;
        state.starts[i] = event->block.start;
        state.ends[i] = event->block.end;
      }
    } else {
      guint i;
      state.outside++;
      if (state.target == 0) state.before_target++;
      state.since_last_target++;
      for (i = 0; i < state.outside_unique; i++) {
        if (state.outside_starts[i] == event->block.start && state.outside_ends[i] == event->block.end) break;
      }
      if (i == state.outside_unique && i < OUTSIDE_SAMPLE_CAPACITY) {
        state.outside_unique++;
        state.outside_starts[i] = event->block.start;
        state.outside_ends[i] = event->block.end;
        state.outside_first[i] = state.observed;
      }
      if (i < OUTSIDE_SAMPLE_CAPACITY) {
        state.outside_hits[i]++;
        state.outside_last[i] = state.observed;
      } else state.outside_overflow++;
    }
    if (state.target >= state.max_blocks || state.outside >= OUTSIDE_BLOCK_BUDGET ||
        now >= state.deadline_us) {
      state.active = 0;
      state.reason = (state.target >= state.max_blocks) ? 2 :
          ((state.outside >= OUTSIDE_BLOCK_BUDGET) ? 5 : 3);
      state.finished_us = now;
      notify = state.reason;
    }
  }
  gum_spinlock_release(&state.lock);
  /* Enter JS only once at a limit; ordinary block processing remains native. */
  if (notify != 0) notify_limit(notify);
}

guint field(guint index) {
  guint result = 0;
  gum_spinlock_acquire(&state.lock);
  switch (index) {
    case 0: result = state.active; break;
    case 1: result = state.reason; break;
    case 2: result = state.observed; break;
    case 3: result = state.target; break;
    case 4: result = state.outside; break;
    case 5: result = state.sample_count; break;
    case 6: result = state.max_blocks; break;
    case 7: result = state.max_samples; break;
    case 8: result = state.delivered; break;
    case 9: result = OUTSIDE_BLOCK_BUDGET; break;
    case 10: result = state.outside_unique; break;
    case 11: result = state.outside_overflow; break;
    case 12: result = state.before_target; break;
    case 13: result = state.target != 0 ? state.since_last_target : 0; break;
    case 14: result = state.first_target_order; break;
    case 15: result = state.last_target_order; break;
  }
  gum_spinlock_release(&state.lock);
  return result;
}

gint64 timestamp(guint index) {
  gint64 result = 0;
  gum_spinlock_acquire(&state.lock);
  switch (index) {
    case 0: result = state.started_us; break;
    case 1: result = state.deadline_us; break;
    case 2: result = state.finished_us; break;
    case 3: result = g_get_monotonic_time(); break;
  }
  gum_spinlock_release(&state.lock);
  return result;
}

gpointer sample(guint index, guint end) {
  gpointer result = NULL;
  gum_spinlock_acquire(&state.lock);
  if (index < state.sample_count) result = end ? state.ends[index] : state.starts[index];
  gum_spinlock_release(&state.lock);
  return result;
}

gpointer outside_sample(guint index, guint end) {
  gpointer result = NULL;
  gum_spinlock_acquire(&state.lock);
  if (index < state.outside_unique) result = end ? state.outside_ends[index] : state.outside_starts[index];
  gum_spinlock_release(&state.lock);
  return result;
}

guint outside_field(guint index, guint field) {
  guint result = 0;
  gum_spinlock_acquire(&state.lock);
  if (index < state.outside_unique) {
    if (field == 0) result = state.outside_hits[index];
    else if (field == 1) result = state.outside_first[index];
    else if (field == 2) result = state.outside_last[index];
  }
  gum_spinlock_release(&state.lock);
  return result;
}
