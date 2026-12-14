/* Linux x86-64, disposable single-threaded profiling worker only. */
#define _GNU_SOURCE
#include <signal.h>
#include <stdint.h>
#include <sys/time.h>
#include <ucontext.h>

static volatile sig_atomic_t count;
static uintptr_t samples[100000];

static void record(int sig, siginfo_t *info, void *ctx) {
    if (count < 100000)
        samples[count++] = ((ucontext_t *)ctx)->uc_mcontext.gregs[REG_RIP];
}

void begin(void) {
    struct sigaction act = {.sa_sigaction = record, .sa_flags = SA_SIGINFO | SA_RESTART};
    struct itimerval timer = {{0, 1000}, {0, 1000}};
    count = 0;
    sigaction(SIGPROF, &act, NULL);
    setitimer(ITIMER_PROF, &timer, NULL);
}

int finish(uintptr_t **out) {
    struct itimerval timer = {0};
    setitimer(ITIMER_PROF, &timer, NULL);
    *out = samples;
    return count;
}
