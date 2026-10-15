#define _GNU_SOURCE
#include <arpa/inet.h>
#include <errno.h>
#include <poll.h>
#include <pty.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <unistd.h>

static volatile sig_atomic_t stopping = 0;
static pid_t child_pid = -1;

static void stop_child(int signal_number) {
    (void)signal_number;
    stopping = 1;
    if (child_pid > 0) {
        kill(child_pid, SIGHUP);
    }
}

static int write_all(int fd, const void *data, size_t length) {
    const unsigned char *cursor = data;
    while (length > 0) {
        ssize_t written = write(fd, cursor, length);
        if (written < 0) {
            if (errno == EINTR) continue;
            return -1;
        }
        cursor += (size_t)written;
        length -= (size_t)written;
    }
    return 0;
}

static int read_all(int fd, void *data, size_t length) {
    unsigned char *cursor = data;
    while (length > 0) {
        ssize_t count = read(fd, cursor, length);
        if (count == 0) return 0;
        if (count < 0) {
            if (errno == EINTR) continue;
            return -1;
        }
        cursor += (size_t)count;
        length -= (size_t)count;
    }
    return 1;
}

static int parse_size(const char *value, int minimum, int maximum) {
    char *end = NULL;
    long parsed = strtol(value, &end, 10);
    if (end == value || *end != '\0' || parsed < minimum || parsed > maximum) {
        return -1;
    }
    return (int)parsed;
}

int main(int argc, char **argv) {
    if (argc < 4) {
        fprintf(stderr, "usage: webpty ROWS COLUMNS PROGRAM [ARG ...]\n");
        return 2;
    }
    int rows = parse_size(argv[1], 5, 500);
    int columns = parse_size(argv[2], 10, 500);
    if (rows < 0 || columns < 0) {
        fprintf(stderr, "webpty: invalid terminal dimensions\n");
        return 2;
    }

    struct winsize size = {
        .ws_row = (unsigned short)rows,
        .ws_col = (unsigned short)columns,
    };
    int master = -1;
    child_pid = forkpty(&master, NULL, NULL, &size);
    if (child_pid < 0) {
        perror("webpty: forkpty");
        return 1;
    }
    if (child_pid == 0) {
        setenv("TERM", "xterm-256color", 1);
        setenv("COLORTERM", "truecolor", 1);
        execv(argv[3], &argv[3]);
        perror("webpty: execv");
        _exit(127);
    }

    signal(SIGTERM, stop_child);
    signal(SIGINT, stop_child);
    signal(SIGHUP, stop_child);
    unsigned char buffer[65536];
    struct pollfd descriptors[2] = {
        { .fd = STDIN_FILENO, .events = POLLIN },
        { .fd = master, .events = POLLIN },
    };

    while (!stopping) {
        int ready = poll(descriptors, 2, -1);
        if (ready < 0) {
            if (errno == EINTR) continue;
            perror("webpty: poll");
            break;
        }
        if (descriptors[1].revents & (POLLIN | POLLHUP)) {
            ssize_t count = read(master, buffer, sizeof(buffer));
            if (count > 0) {
                if (write_all(STDOUT_FILENO, buffer, (size_t)count) < 0) break;
            } else if (count == 0 || (errno != EINTR && errno != EIO)) {
                break;
            } else if (errno == EIO) {
                break;
            }
        }
        if (descriptors[0].revents & (POLLIN | POLLHUP)) {
            unsigned char header[5];
            int header_result = read_all(STDIN_FILENO, header, sizeof(header));
            if (header_result <= 0) break;
            uint32_t network_length;
            memcpy(&network_length, header + 1, sizeof(network_length));
            uint32_t length = ntohl(network_length);
            if (length > sizeof(buffer)) {
                fprintf(stderr, "webpty: input frame exceeds 64 KiB\n");
                break;
            }
            int payload_result = read_all(STDIN_FILENO, buffer, length);
            if (payload_result <= 0) break;
            if (header[0] == 'D') {
                if (write_all(master, buffer, length) < 0) break;
            } else if (header[0] == 'R' && length == 8) {
                uint32_t encoded_rows;
                uint32_t encoded_columns;
                memcpy(&encoded_rows, buffer, 4);
                memcpy(&encoded_columns, buffer + 4, 4);
                size.ws_row = (unsigned short)ntohl(encoded_rows);
                size.ws_col = (unsigned short)ntohl(encoded_columns);
                if (ioctl(master, TIOCSWINSZ, &size) < 0) {
                    perror("webpty: TIOCSWINSZ");
                }
            }
        }
        if (descriptors[0].revents & (POLLERR | POLLNVAL)) break;
    }

    close(master);
    kill(child_pid, SIGHUP);
    int status = 0;
    while (waitpid(child_pid, &status, 0) < 0 && errno == EINTR) {}
    if (WIFEXITED(status)) return WEXITSTATUS(status);
    if (WIFSIGNALED(status)) return 128 + WTERMSIG(status);
    return 1;
}
