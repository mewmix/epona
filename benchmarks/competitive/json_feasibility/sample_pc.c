/* Benchmark-only Linux/x86-64 statistical sampler. One worker thread. */
#define _GNU_SOURCE
#include <signal.h>
#include <stdint.h>
#include <string.h>
#include <sys/time.h>
#include <ucontext.h>

#define SAMPLE_CAP 65536
static uintptr_t samples[SAMPLE_CAP];
static volatile sig_atomic_t count;
static struct sigaction previous_action;
static struct itimerval previous_timer;

static void capture(int signo, siginfo_t *info, void *context) {
    (void)signo;
    (void)info;
    sig_atomic_t i = count;
    if (i < SAMPLE_CAP) {
        const ucontext_t *ucontext = context;
        samples[i] = (uintptr_t)ucontext->uc_mcontext.gregs[REG_RIP];
        count = i + 1;
    }
}

int sample_start(void) {
    struct sigaction action = {0};
    action.sa_sigaction = capture;
    action.sa_flags = SA_SIGINFO | SA_RESTART;
    sigemptyset(&action.sa_mask);
    count = 0;
    if (sigaction(SIGPROF, &action, &previous_action) != 0) return -1;
    const struct itimerval timer = {.it_interval = {0, 997}, .it_value = {0, 997}};
    if (setitimer(ITIMER_PROF, &timer, &previous_timer) == 0) return 0;
    sigaction(SIGPROF, &previous_action, NULL);
    return -1;
}

int sample_stop(uintptr_t *output, int capacity) {
    sigset_t blocked, previous_mask;
    sigemptyset(&blocked);
    sigaddset(&blocked, SIGPROF);
    if (sigprocmask(SIG_BLOCK, &blocked, &previous_mask) != 0) return -1;
    const struct itimerval disabled = {0};
    setitimer(ITIMER_PROF, &disabled, NULL);
    const struct timespec no_wait = {0};
    while (sigtimedwait(&blocked, NULL, &no_wait) == SIGPROF) {}
    int copied = count < capacity ? count : capacity;
    memcpy(output, samples, (size_t)copied * sizeof(*output));
    sigaction(SIGPROF, &previous_action, NULL);
    setitimer(ITIMER_PROF, &previous_timer, NULL);
    sigprocmask(SIG_SETMASK, &previous_mask, NULL);
    return copied;
}
