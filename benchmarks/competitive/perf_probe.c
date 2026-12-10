#include <errno.h>
#include <linux/perf_event.h>
#include <stdio.h>
#include <string.h>
#include <sys/syscall.h>
#include <unistd.h>

int main(void) {
    unsigned long events[] = {PERF_COUNT_HW_INSTRUCTIONS, PERF_COUNT_HW_CPU_CYCLES,
                              PERF_COUNT_HW_CACHE_MISSES, PERF_COUNT_HW_BRANCH_MISSES};
    const char *names[] = {"instructions", "cycles", "cache-misses", "branch-misses"};
    for (unsigned i = 0; i < sizeof events / sizeof events[0]; ++i) {
        struct perf_event_attr attr = {.type = PERF_TYPE_HARDWARE, .size = sizeof attr,
                                      .config = events[i], .disabled = 1,
                                      .exclude_kernel = 1, .exclude_hv = 1};
        int fd = syscall(SYS_perf_event_open, &attr, 0, -1, -1, 0);
        if (fd < 0) printf("%s: %s (errno=%d)\n", names[i], strerror(errno), errno);
        else { printf("%s: available\n", names[i]); close(fd); }
    }
}
