/* Log every program a process tree starts, and with SEAMS_NET_LOG every connect, for tests of what a run used.

   Loaded with LD_PRELOAD. Each exec or spawn appends one line, the program and its arguments split by tabs, to
   the file named by SEAMS_EXEC_LOG, with line breaks and tabs inside them made spaces. The real call then runs unchanged. */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <fcntl.h>
#include <spawn.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

static void note(const char *program, char *const argv[]) {
    const char *log = getenv("SEAMS_EXEC_LOG");
    char line[8192];
    size_t used = 0;
    if (log == NULL || program == NULL) {
        return;
    }
    for (int index = -1; used < sizeof(line) - 2; index++) {
        const char *part = index < 0 ? program : (argv != NULL ? argv[index] : NULL);
        if (part == NULL) {
            break;
        }
        size_t size = strlen(part);
        if (size > sizeof(line) - 2 - used) {
            size = sizeof(line) - 2 - used;
        }
        for (size_t at = 0; at < size; at++) {
            char next = part[at];
            line[used++] = (next == '\n' || next == '\t' || next == '\r') ? ' ' : next;
        }
        line[used++] = '\t';
    }
    line[used ? used - 1 : 0] = '\n';
    int file = open(log, O_WRONLY | O_APPEND | O_CREAT | O_CLOEXEC, 0644);
    if (file >= 0) {
        ssize_t written = write(file, line, used ? used : 1);
        (void)written;
        close(file);
    }
}

#define REAL(name) ((__typeof__(&name))dlsym(RTLD_NEXT, #name))

int execve(const char *path, char *const argv[], char *const envp[]) {
    note(path, argv);
    return REAL(execve)(path, argv, envp);
}

int execv(const char *path, char *const argv[]) {
    note(path, argv);
    return REAL(execv)(path, argv);
}

int execvp(const char *file, char *const argv[]) {
    note(file, argv);
    return REAL(execvp)(file, argv);
}

int execvpe(const char *file, char *const argv[], char *const envp[]) {
    note(file, argv);
    return REAL(execvpe)(file, argv, envp);
}

int fexecve(int fd, char *const argv[], char *const envp[]) {
    note("(fexecve)", argv);
    return REAL(fexecve)(fd, argv, envp);
}

int posix_spawn(pid_t *pid, const char *path, const posix_spawn_file_actions_t *actions,
                const posix_spawnattr_t *attributes, char *const argv[], char *const envp[]) {
    note(path, argv);
    return REAL(posix_spawn)(pid, path, actions, attributes, argv, envp);
}

int posix_spawnp(pid_t *pid, const char *file, const posix_spawn_file_actions_t *actions,
                 const posix_spawnattr_t *attributes, char *const argv[], char *const envp[]) {
    note(file, argv);
    return REAL(posix_spawnp)(pid, file, actions, attributes, argv, envp);
}

/* With SEAMS_NET_LOG set, also log each socket connect and each name lookup, one line each, such as
   "connect 127.0.0.1:11434", "connect [::1]:80", "connect unix:/run/x" or "lookup example.com". A process that
   goes around a proxy still shows up here. Lookups glibc makes inside itself are not seen, so the name is logged
   at getaddrinfo and gethostbyname instead. */
#include <arpa/inet.h>
#include <netdb.h>
#include <netinet/in.h>
#include <stdio.h>
#include <sys/socket.h>
#include <sys/un.h>

static void note_net(const char *kind, const char *what) {
    const char *log = getenv("SEAMS_NET_LOG");
    char line[512];
    if (log == NULL) {
        return;
    }
    int size = snprintf(line, sizeof(line), "%s %s\n", kind, what);
    if (size <= 0) {
        return;
    }
    if ((size_t)size >= sizeof(line)) {
        size = sizeof(line) - 1;
        line[size - 1] = '\n';
    }
    int file = open(log, O_WRONLY | O_APPEND | O_CREAT | O_CLOEXEC, 0644);
    if (file >= 0) {
        ssize_t written = write(file, line, (size_t)size);
        (void)written;
        close(file);
    }
}

static void describe(const struct sockaddr *address, char *text, size_t room) {
    char host[INET6_ADDRSTRLEN] = "";
    if (address == NULL) {
        snprintf(text, room, "(none)");
    } else if (address->sa_family == AF_INET) {
        const struct sockaddr_in *inet = (const struct sockaddr_in *)address;
        inet_ntop(AF_INET, &inet->sin_addr, host, sizeof(host));
        snprintf(text, room, "%s:%u", host, ntohs(inet->sin_port));
    } else if (address->sa_family == AF_INET6) {
        const struct sockaddr_in6 *inet6 = (const struct sockaddr_in6 *)address;
        inet_ntop(AF_INET6, &inet6->sin6_addr, host, sizeof(host));
        snprintf(text, room, "[%s]:%u", host, ntohs(inet6->sin6_port));
    } else if (address->sa_family == AF_UNIX) {
        snprintf(text, room, "unix:%s", ((const struct sockaddr_un *)address)->sun_path);
    } else {
        snprintf(text, room, "family-%d", address->sa_family);
    }
}

int connect(int fd, const struct sockaddr *address, socklen_t length) {
    char text[300];
    describe(address, text, sizeof(text));
    note_net("connect", text);
    return REAL(connect)(fd, address, length);
}

int getaddrinfo(const char *node, const char *service, const struct addrinfo *hints, struct addrinfo **result) {
    note_net("lookup", node != NULL ? node : "(none)");
    return REAL(getaddrinfo)(node, service, hints, result);
}

struct hostent *gethostbyname(const char *name) {
    note_net("lookup", name != NULL ? name : "(none)");
    return REAL(gethostbyname)(name);
}
