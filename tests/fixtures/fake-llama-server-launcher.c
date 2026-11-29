/* TEST FIXTURE ONLY. A native executable that embeds Python and runs fake_llama_server.py, so the
 * process's /proc/<pid>/exe is this binary (as for the real llama-server). Built by
 * tests/test_aetherion_acceptance.py with FAKE_SCRIPT and FAKE_HOME defined. */
#include <Python.h>
#include <stdlib.h>

int main(int argc, char **argv) {
    char **nargv = malloc(sizeof(char *) * (size_t)(argc + 2));
    if (!nargv) return 70;
    setenv("PYTHONHOME", FAKE_HOME, 1);
    nargv[0] = argv[0];
    nargv[1] = FAKE_SCRIPT;
    for (int i = 1; i < argc; i++) nargv[i + 1] = argv[i];
    nargv[argc + 1] = NULL;
    return Py_BytesMain(argc + 1, nargv);
}
