/* Avvio di Taglio.app: carica il Python incluso nell'app ed esegue macmain.py (stesso processo, cosi' il Dock mostra "Taglio"). */
#include <dlfcn.h>
#include <limits.h>
#include <mach-o/dyld.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static void cut(char *p) { char *s = strrchr(p, '/'); if (s) *s = 0; }

int main(int argc, char **argv) {
    char exe[PATH_MAX], real[PATH_MAX], contents[PATH_MAX], home[PATH_MAX], lib[PATH_MAX], script[PATH_MAX];
    uint32_t sz = sizeof(exe);
    if (_NSGetExecutablePath(exe, &sz) != 0 || !realpath(exe, real)) return 1;
    strcpy(contents, real); cut(contents); cut(contents);              /* .../Taglio.app/Contents */
    snprintf(home, sizeof home, "%s/Resources/python", contents);
    snprintf(lib, sizeof lib, "%s/lib/libpython3.12.dylib", home);
    snprintf(script, sizeof script, "%s/Resources/app/mac/macmain.py", contents);
    setenv("PYTHONHOME", home, 1);
    setenv("PYTHONDONTWRITEBYTECODE", "1", 1);
    setenv("PYTHONNOUSERSITE", "1", 1);
    unsetenv("PYTHONPATH");
    void *h = dlopen(lib, RTLD_NOW | RTLD_GLOBAL);
    if (!h) { fprintf(stderr, "Taglio: %s\n", dlerror()); return 1; }
    int (*pymain)(int, char **) = (int (*)(int, char **))dlsym(h, "Py_BytesMain");
    if (!pymain) return 1;
    if (getenv("TAGLIO_PY_DIRECT")) {          /* processi interni (motore AI): Python normale */
        unsetenv("TAGLIO_PY_DIRECT");
        return pymain(argc, argv);
    }
    char **nv = calloc((size_t)argc + 3, sizeof(char *));
    int n = 0;
    nv[n++] = argv[0];
    nv[n++] = script;
    for (int i = 1; i < argc; i++) if (strncmp(argv[i], "-psn", 4) != 0) nv[n++] = argv[i];
    nv[n] = NULL;
    return pymain(n, nv);
}
