#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/resource.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

/*
 * Usage: launch <stats-file> <program> [args...]
 *
 * Reads CLOCK_MONOTONIC, forks, and execs the program in the child.  The
 * parent waits with wait4, reads the clock again, and writes the timing and
 * resource usage to <stats-file>.  It then exits with the child's exit code
 * or kills itself with the child's fatal signal.  Signal handlers are
 * installed for SIGINT/SIGTERM in the launcher so terminal-generated Ctrl-C
 * or a timeout signal reaches the child (which resets them to SIG_DFL)
 * while the launcher stays alive to collect wait4 and write the stats.
 */

static uint64_t mono_ns(void)
{
    struct timespec ts;
    if (clock_gettime(CLOCK_MONOTONIC, &ts) != 0)
        return 0;
    return (uint64_t)ts.tv_sec * 1000000000ull + (uint64_t)ts.tv_nsec;
}

static void noop_handler(int sig)
{
    (void)sig;
}

static int write_all(int fd, const char *buf, size_t len)
{
    size_t off = 0;
    while (off < len) {
        ssize_t n = write(fd, buf + off, len - off);
        if (n < 0) {
            if (errno == EINTR)
                continue;
            return -1;
        }
        off += (size_t)n;
    }
    return 0;
}

static int write_stats(const char *path, uint64_t start_ns, uint64_t end_ns,
                       const struct rusage *ru, int exit_code, int sig)
{
    char buf[512];
    double user = (double)ru->ru_utime.tv_sec +
                  (double)ru->ru_utime.tv_usec / 1000000.0;
    double sys = (double)ru->ru_stime.tv_sec +
                 (double)ru->ru_stime.tv_usec / 1000000.0;
    int n = snprintf(buf, sizeof(buf),
                     "start_ns %llu\n"
                     "end_ns %llu\n"
                     "user_s %.9f\n"
                     "sys_s %.9f\n"
                     "maxrss_kb %ld\n"
                     "exit_code %d\n"
                     "signal %d\n",
                     (unsigned long long)start_ns,
                     (unsigned long long)end_ns,
                     user, sys, (long)ru->ru_maxrss, exit_code, sig);
    if (n < 0 || (size_t)n >= sizeof(buf))
        return -1;
    int fd = open(path, O_WRONLY | O_CREAT | O_TRUNC, 0644);
    if (fd < 0)
        return -1;
    int rc = write_all(fd, buf, (size_t)n);
    if (close(fd) != 0 && rc == 0)
        rc = -1;
    return rc;
}

int main(int argc, char **argv)
{
    if (argc < 3)
        return 2;
    const char *stats_path = argv[1];

    struct sigaction sa;
    memset(&sa, 0, sizeof(sa));
    sa.sa_handler = noop_handler;
    sigemptyset(&sa.sa_mask);
    sa.sa_flags = 0;
    sigaction(SIGINT, &sa, NULL);
    sigaction(SIGTERM, &sa, NULL);

    uint64_t start_ns = mono_ns();
    pid_t pid = fork();
    if (pid < 0) {
        char buf[128];
        int n = snprintf(buf, sizeof(buf), "fork_failed %d\n", errno);
        int fd = open(stats_path, O_WRONLY | O_CREAT | O_TRUNC, 0644);
        if (fd >= 0) {
            write_all(fd, buf, (size_t)n);
            close(fd);
        }
        return 127;
    }
    if (pid == 0) {
        /* The child gets normal default signal actions, including Ctrl-C. */
        signal(SIGINT, SIG_DFL);
        signal(SIGTERM, SIG_DFL);
        execv(argv[2], &argv[2]);
        _exit(127);
    }

    int status = 0;
    struct rusage ru;
    memset(&ru, 0, sizeof(ru));
    pid_t w;
    do {
        w = wait4(pid, &status, 0, &ru);
    } while (w < 0 && errno == EINTR);

    uint64_t end_ns = mono_ns();

    if (w < 0) {
        char buf[128];
        int n = snprintf(buf, sizeof(buf), "wait_failed %d\n", errno);
        int fd = open(stats_path, O_WRONLY | O_CREAT | O_TRUNC, 0644);
        if (fd >= 0) {
            write_all(fd, buf, (size_t)n);
            close(fd);
        }
        return 127;
    }

    int exit_code = -1;
    int sig = 0;
    if (WIFEXITED(status)) {
        exit_code = WEXITSTATUS(status);
    } else if (WIFSIGNALED(status)) {
        sig = WTERMSIG(status);
    }

    (void)write_stats(stats_path, start_ns, end_ns, &ru, exit_code, sig);

    if (sig != 0) {
        struct sigaction dfl;
        memset(&dfl, 0, sizeof(dfl));
        dfl.sa_handler = SIG_DFL;
        sigemptyset(&dfl.sa_mask);
        sigaction(sig, &dfl, NULL);
        sigset_t set;
        sigemptyset(&set);
        sigaddset(&set, sig);
        sigprocmask(SIG_UNBLOCK, &set, NULL);
        kill(getpid(), sig);
        _exit(128 + sig);
    }
    return exit_code;
}
