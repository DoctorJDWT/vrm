// The production entry point runs below with Windows driver calls routed to these fakes.
// Build and run with Test-PersistentAdapters.ps1. No fake forwards a mutation to Windows.
#define UNICODE
#include <windows.h>
#include <setupapi.h>
#include <newdev.h>
#include <cfgmgr32.h>
#undef NDEBUG
#include <assert.h>
#include <wchar.h>
#include <string.h>

enum { N = 9 };
static struct {
    BOOL present[N], foreign[N];
    ULONG status[N], problem[N];
    int opened, registered, bound, removed[N], removalCount, staged, loaded;
    int failBinding, failRegister, rebootSlot, failRemove, failStage, disableFailures;
} env;

static BOOL failure(DWORD code) { SetLastError(code); return FALSE; }
static int slot(PCWSTR id) {
    assert(wcslen(id) == wcslen(L"ROOT\\VRMWORKSPACE\\0000"));
    assert(!wcsncmp(id, L"ROOT\\VRMWORKSPACE\\000", wcslen(id)-1));
    int i = id[wcslen(id)-1] - L'0';
    assert(i >= 0 && i < N);
    return i;
}
static BOOL fakeOpen(PCWSTR id, PSP_DEVINFO_DATA data) {
    int i = slot(id);
    env.opened |= 1 << i;
    data->DevInst = i;
    return env.present[i] || failure(ERROR_NO_SUCH_DEVINST);
}
static BOOL fakeProperty(int i, DWORD *type, BYTE *buffer, DWORD capacity, DWORD *size) {
    static const WCHAR expected[] = L"Root\\MttVDD\0", foreign[] = L"Root\\Other\0";
    *type = REG_MULTI_SZ;
    *size = env.foreign[i] ? sizeof(foreign) : sizeof(expected);
    assert(capacity >= *size);
    memcpy(buffer, env.foreign[i] ? foreign : expected, *size);
    return TRUE;
}
static BOOL fakeClass(DI_FUNCTION action, int i) {
    if (action == DIF_REGISTERDEVICE) {
        assert(!env.present[i]);
        if (env.failRegister == i) return failure(ERROR_ACCESS_DENIED);
        env.present[i] = TRUE;
        env.registered |= 1 << i;
    } else {
        assert(action == DIF_REMOVE && env.present[i] && env.removalCount < N);
        env.removed[env.removalCount++] = i;
        if (env.failRemove == i) return failure(ERROR_ACCESS_DENIED);
        env.present[i] = FALSE;
    }
    return TRUE;
}
static BOOL WINAPI fakeInstall(HWND hwnd, HDEVINFO set, PSP_DEVINFO_DATA data, PSP_DRVINFO_DATA_W driver,
                               DWORD flags, PBOOL reboot) {
    int i = data->DevInst;
    assert(env.present[i]);
    env.bound |= 1 << i;
    *reboot = env.rebootSlot == i;
    if (env.failBinding == i) return failure(ERROR_INSTALL_FAILURE);
    env.status[i] = DN_STARTED;
    env.problem[i] = 0;
    return TRUE;
}
static BOOL fakeStage(PCWSTR path) {
    assert(wcsstr(path, L"\\driver\\MttVDD.inf"));
    env.staged++;
    return !env.failStage || failure(ERROR_FILE_NOT_FOUND);
}
static CONFIGRET fakeSetEnabled(int i, BOOL enabled) {
    if (!enabled && env.disableFailures > 0) {
        env.disableFailures--;
        return CR_FAILURE;
    }
    env.status[i] = enabled ? DN_STARTED : DN_HAS_PROBLEM;
    env.problem[i] = enabled ? 0 : CM_PROB_DISABLED;
    return CR_SUCCESS;
}
#define SetupCopyOEMInfW(path, ...) fakeStage(path)
#define LoadLibraryExW(...) (env.loaded++, (HMODULE)1)
#define GetProcAddress(...) ((FARPROC)fakeInstall)
#define FreeLibrary(...) TRUE
#define SetupDiCreateDeviceInfoList(...) ((HDEVINFO)1)
#define SetupDiDestroyDeviceInfoList(...) TRUE
#define SetupDiOpenDeviceInfoW(set,id,parent,flags,data) fakeOpen(id,data)
#define SetupDiGetDeviceRegistryPropertyW(set,data,prop,type,buf,cap,size) fakeProperty((data)->DevInst,type,buf,cap,size)
#define SetupDiCreateDeviceInfoW(set,id,guid,desc,parent,flags,data) ((data)->DevInst=slot(id),TRUE)
#define SetupDiSetDeviceRegistryPropertyW(...) TRUE
#define SetupDiCallClassInstaller(action,set,data) fakeClass(action,(data)->DevInst)
#define CM_Get_DevNode_Status(stat,prob,i,flags) (*(stat)=env.status[i],*(prob)=env.problem[i],CR_SUCCESS)
#define CM_Enable_DevNode(i, flags) fakeSetEnabled(i, TRUE)
#define CM_Disable_DevNode(i, flags) (assert((flags) == CM_DISABLE_PERSIST), fakeSetEnabled(i, FALSE))
#define main productionMain
#include "PersistentAdapters.c"
#undef main

static void reset(void) {
    memset(&env, 0, sizeof(env));
    env.failBinding = env.failRegister = env.rebootSlot = env.failRemove = -1;
}
static int run(char *arg) {
    char *argv[] = {"helper", arg};
    return productionMain(2, argv);
}
int main(void) {
    enum { all = 63, sides = all ^ (1 << 2) };
    reset();
    assert(run("provision-center") == 0);
    assert(env.staged == 1 && env.registered == all && env.bound == all);
    env.bound = env.registered = env.opened = 0;
    assert(run("install") == 0);
    assert(env.opened == sides && !env.registered && !env.bound);
    env.loaded = 0;
    assert(run("verify-sides") == 0);
    assert(run("disconnect") == 0);
    for (int i = 0; i < 6; i++) assert(env.present[i] && env.problem[i] == CM_PROB_DISABLED);
    assert(changeAdapterState(TRUE, FALSE, maintenanceSlots) == 0);
    env.disableFailures = 1;
    assert(changeAdapterState(FALSE, FALSE, 1) == 0 && env.problem[0] == CM_PROB_DISABLED);
    assert(changeAdapterState(TRUE, FALSE, 1) == 0);
    assert(run("verify-sides") == 0);
    env.status[1] = DN_HAS_PROBLEM;
    env.problem[1] = CM_PROB_FAILED_INSTALL;
    assert(run("verify-sides") == ERROR_NOT_READY);
    assert(!env.loaded && !env.registered && !env.bound && !env.removalCount);
    assert(run("install") == 0 && env.bound == (1 << 1));
    env.problem[1] = CM_PROB_DISABLED;
    env.status[1] = DN_HAS_PROBLEM;
    env.bound = 0;
    assert(run("install") == ERROR_NOT_READY && !env.bound);
    env.loaded = 0;
    assert(run("remove") == 0 && env.removalCount == 5 && env.present[2]);
    assert(run("verify-sides") == ERROR_NO_SUCH_DEVINST && !env.loaded);
    assert(run("uninstall") == 0 && env.removalCount == 6 && env.removed[5] == 2);
    reset();
    env.present[1] = TRUE;  // Repair this pre-existing node, then fail on a later new one.
    env.failBinding = 4;
    env.failRemove = 3;
    assert(run("install") == ERROR_INSTALL_FAILURE);
    assert(env.removalCount == 3 && env.removed[0] == 4 && env.removed[1] == 3 && env.removed[2] == 0);
    assert(env.present[1] && env.present[3] && !env.present[0] && !env.present[4]);
    reset();
    env.failRegister = 1;
    assert(run("install") == ERROR_ACCESS_DENIED);
    assert(env.registered == 1 && env.removalCount == 1 && env.removed[0] == 0);
    reset();
    env.present[0] = env.foreign[0] = TRUE;
    assert(run("uninstall") == ERROR_INVALID_DATA && !env.removalCount);
    reset();
    env.rebootSlot = 1;
    assert(run("install") == ERROR_SUCCESS_REBOOT_REQUIRED && !env.removalCount && env.present[1]);
    env.rebootSlot = -1;
    env.registered = 0;
    assert(run("install") == 0 && env.registered == (sides & ~3));
    reset();
    env.failStage = TRUE;
    assert(run("provision-center") == ERROR_FILE_NOT_FOUND && !env.opened && !env.registered);
    reset();
    unsigned selected = (1 << 2) | (1 << 8);
    char *install[] = {"helper", "provision-center"};
    assert(manageAdapters(2, install, FALSE, FALSE, FALSE, selected) == 0);
    assert(env.registered == selected && env.bound == selected && env.opened == selected);
    puts("Native provisioning, read-only health, retry and rollback assertions passed.");
    return 0;
}
