/*
 * Compiled replacement for pyenv's `python` shims.
 *
 * pyenv's shim is a script that starts up to sixteen further scripts to choose a
 * Python version. macOS keeps 1 KB of kernel memory for each script started, until
 * the next restart. This program makes the same choice without starting a script and
 * replaces itself with the chosen interpreter.
 *
 * It decides only the plain cases: the system Python, or one installed version named
 * exactly or by a major.minor prefix. In every other case it hands the command to
 * pyenv, unchanged. See README.md.
 *
 * PYENV_ROOT_PATH and PYENV_PROGRAM_PATH are set by install.py.
 */
#include <ctype.h>
#include <dirent.h>
#include <errno.h>
#include <limits.h>
#include <mach-o/dyld.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#define VERSIONS PYENV_ROOT_PATH "/versions"
#define SHIMS PYENV_ROOT_PATH "/shims"

static const char *program;
static char **arguments;

static _Noreturn void hand_to_pyenv(void) {
    int count = 0;
    while (arguments[count]) count++;
    char **values = calloc((size_t)count + 4, sizeof *values);
    if (values) {
        int next = 0;
        values[next++] = PYENV_PROGRAM_PATH;
        values[next++] = "exec";
        values[next++] = (char *)program;
        for (int i = 1; i < count; i++) values[next++] = arguments[i];
        setenv("PYENV_ROOT", PYENV_ROOT_PATH, 1);
        execv(PYENV_PROGRAM_PATH, values);
    }
    fprintf(stderr, "pyenv launcher: cannot start %s: %s\n", PYENV_PROGRAM_PATH, strerror(errno));
    exit(127);
}

static int is_directory(const char *path) {
    struct stat status;
    return stat(path, &status) == 0 && S_ISDIR(status.st_mode);
}

static int is_program(const char *path) {
    struct stat status;
    return stat(path, &status) == 0 && S_ISREG(status.st_mode) && access(path, X_OK) == 0;
}

/* A plain absolute path needs no normalization by the shell. */
static int is_plain_path(const char *path) {
    size_t length = strlen(path);
    if (path[0] != '/' || length >= PATH_MAX) return 0;
    if (length > 1 && path[length - 1] == '/') return 0;
    return !strstr(path, "//") && !strstr(path, "/./") && !strstr(path, "/../") &&
           !(length >= 2 && !strcmp(path + length - 2, "/.")) &&
           !(length >= 3 && !strcmp(path + length - 3, "/.."));
}

/* The directory as the shell reports it: $PWD when it is still correct. */
static const char *working_directory(void) {
    static char physical[PATH_MAX];
    struct stat named, actual;
    const char *logical = getenv("PWD");
    if (logical && is_plain_path(logical) && stat(logical, &named) == 0 && stat(".", &actual) == 0 &&
        named.st_dev == actual.st_dev && named.st_ino == actual.st_ino)
        return logical;
    return getcwd(physical, sizeof physical) && is_plain_path(physical) ? physical : NULL;
}

/* Reads the version file in `directory` or its nearest parent. Returns 1 when one was found. */
static int find_version_file(const char *directory, char *found, size_t size) {
    char root[PATH_MAX];
    struct stat status;
    strlcpy(root, strcmp(directory, "/") ? directory : "", sizeof root);
    for (;;) {
        if ((size_t)snprintf(found, size, "%s/.python-version", root) >= size) hand_to_pyenv();
        if (stat(found, &status) == 0 && S_ISREG(status.st_mode)) return 1;
        char *separator = strrchr(root, '/');
        if (!separator) return 0;
        *separator = '\0';
    }
}

/* Accepts a file that holds one plain version name and nothing else. */
static void read_version_file(const char *path, char *version, size_t size) {
    char text[256];
    FILE *file = fopen(path, "r");
    if (!file) hand_to_pyenv();
    size_t length = fread(text, 1, sizeof text - 1, file);
    fclose(file);
    if (length == 0 || length == sizeof text - 1 || memchr(text, '\0', length)) hand_to_pyenv();
    text[length] = '\0';
    char *rest = text;
    char *word = strsep(&rest, "\n");
    if (rest && *rest) hand_to_pyenv();
    if (*word == '\0' || strlcpy(version, word, size) >= size) hand_to_pyenv();
}

static int is_number(const char *text, size_t length) {
    if (length == 0 || length > 6) return 0;
    for (size_t i = 0; i < length; i++)
        if (!isdigit((unsigned char)text[i])) return 0;
    return 1;
}

/* Finds the newest installed release for a major.minor prefix. */
static void resolve_prefix(char *version, size_t size) {
    const char *dot = strchr(version, '.');
    if (!dot || !is_number(version, (size_t)(dot - version)) || !is_number(dot + 1, strlen(dot + 1)))
        hand_to_pyenv();
    size_t length = strlen(version);
    long newest = -1;
    DIR *directory = opendir(VERSIONS);
    if (!directory) hand_to_pyenv();
    for (struct dirent *entry; (entry = readdir(directory));) {
        const char *name = entry->d_name;
        if (strncmp(name, version, length) || (name[length] != '.' && name[length] != '-')) continue;
        const char *release = name + length + 1;
        /* Pre-releases, environments and other builds follow rules that pyenv owns. */
        if (name[length] != '.' || entry->d_type != DT_DIR || !is_number(release, strlen(release)))
            hand_to_pyenv();
        if (atol(release) > newest) newest = atol(release);
    }
    closedir(directory);
    if (newest < 0) hand_to_pyenv();
    char prefix[64];
    strlcpy(prefix, version, sizeof prefix);
    if ((size_t)snprintf(version, size, "%s.%ld", prefix, newest) >= size) hand_to_pyenv();
}

/* Finds the program on PATH, leaving out the shims. */
static void find_system_program(char *found, size_t size) {
    const char *path = getenv("PATH");
    if (!path || strchr(path, '~')) hand_to_pyenv();
    for (const char *start = path;; ) {
        size_t length = strcspn(start, ":"), named = length;
        while (named > 1 && start[named - 1] == '/') named--;
        if (named != strlen(SHIMS) || strncmp(start, SHIMS, named)) {
            if (length == 0 || start[0] != '/') hand_to_pyenv();
            if ((size_t)snprintf(found, size, "%.*s/%s", (int)length, start, program) >= size) hand_to_pyenv();
            if (is_program(found)) return;
        }
        if (start[length] == '\0') hand_to_pyenv();
        start += length + 1;
    }
}

int main(int count, char **values) {
    static char own_path[PATH_MAX], version_file[PATH_MAX], target[PATH_MAX];
    char version[64] = "";
    uint32_t size = sizeof own_path;
    (void)count;
    arguments = values;
    if (_NSGetExecutablePath(own_path, &size) != 0) {
        fprintf(stderr, "pyenv launcher: its own path is too long\n");
        return 127;
    }
    const char *separator = strrchr(own_path, '/');
    program = separator ? separator + 1 : own_path;

    const char *debug = getenv("PYENV_DEBUG");
    if (debug && *debug) hand_to_pyenv();

    const char *current = working_directory();
    const char *selected = getenv("PYENV_DIR");
    if (!selected || !*selected) selected = current;
    if (!selected || !current || !is_plain_path(selected) || !is_directory(selected)) hand_to_pyenv();

    const char *requested = getenv("PYENV_VERSION");
    if (requested && *requested) {
        if (strlcpy(version, requested, sizeof version) >= sizeof version) hand_to_pyenv();
    } else if (find_version_file(selected, version_file, sizeof version_file) ||
               (strcmp(selected, current) && find_version_file(current, version_file, sizeof version_file)) ||
               access(strcpy(version_file, PYENV_ROOT_PATH "/version"), F_OK) == 0) {
        read_version_file(version_file, version, sizeof version);
    } else {
        strcpy(version, "system");
    }

    if (strcmp(version, "system") == 0) {
        find_system_program(target, sizeof target);
    } else {
        if (!isdigit((unsigned char)version[0]) ||
            strspn(version, "0123456789.") != strlen(version)) hand_to_pyenv();
        if (snprintf(target, sizeof target, VERSIONS "/%s", version) < 0) hand_to_pyenv();
        if (!is_directory(target)) resolve_prefix(version, sizeof version);
        snprintf(target, sizeof target, VERSIONS "/%s/bin/%s", version, program);
        if (!is_program(target)) hand_to_pyenv();
        const char *path = getenv("PATH");
        if (!path) hand_to_pyenv();
        size_t length = strlen(target) + strlen(path) + 2;
        char *extended = malloc(length);
        if (!extended) hand_to_pyenv();
        snprintf(extended, length, VERSIONS "/%s/bin:%s", version, path);
        setenv("PATH", extended, 1);
    }
    /* pyenv passes its choice on, so that programs started by Python use the same version. */
    setenv("PYENV_ROOT", PYENV_ROOT_PATH, 1);
    setenv("PYENV_DIR", selected, 1);
    setenv("PYENV_VERSION", version, 1);
    values[0] = target;
    execv(target, values);
    fprintf(stderr, "pyenv launcher: cannot start %s: %s\n", target, strerror(errno));
    return 126;
}
