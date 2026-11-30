#define UNICODE
#include <windows.h>
#include <setupapi.h>
#include <newdev.h>
#include <cfgmgr32.h>
#include <stdio.h>
#include <string.h>
#include <wchar.h>

static const GUID display = {0x4d36e968,0xe325,0x11ce,{0xbf,0xc1,0x08,0x00,0x2b,0xe1,0x03,0x18}};
static const WCHAR *const ids[] = {
    L"ROOT\\VRMWORKSPACE\\0000", L"ROOT\\VRMWORKSPACE\\0001", L"ROOT\\VRMWORKSPACE\\0002",
    L"ROOT\\VRMWORKSPACE\\0003", L"ROOT\\VRMWORKSPACE\\0004", L"ROOT\\VRMWORKSPACE\\0005"
};
static const WCHAR *const descriptions[] = {
    L"VRM left adapter", L"VRM right adapter", L"VRM center adapter",
    L"VRM monitor 4 adapter", L"VRM monitor 5 adapter", L"VRM monitor 6 adapter"
};
enum { adapterCount = ARRAYSIZE(ids), centerIndex = 2 };
static const WCHAR hardware[] = L"Root\\MttVDD\0";

int main(int argc, char **argv)
{
    if (argc != 2) return ERROR_INVALID_PARAMETER;
    BOOL provisionCenter = strcmp(argv[1], "provision-center") == 0;
    BOOL uninstall = strcmp(argv[1], "uninstall") == 0;
    BOOL verify = strcmp(argv[1], "verify-sides") == 0;
    if (!verify && !provisionCenter && !uninstall && strcmp(argv[1], "install") && strcmp(argv[1], "remove"))
        return ERROR_INVALID_PARAMETER;
    if (provisionCenter) {
        WCHAR path[MAX_PATH];
        DWORD length = GetModuleFileNameW(NULL, path, MAX_PATH);
        if (!length || length >= MAX_PATH) return ERROR_FILENAME_EXCED_RANGE;
        WCHAR *file = wcsrchr(path, L'\\');
        if (!file || wcscpy_s(file + 1, MAX_PATH - (file + 1 - path), L"driver\\MttVDD.inf"))
            return ERROR_FILENAME_EXCED_RANGE;
        if (!SetupCopyOEMInfW(path, NULL, SPOST_PATH, 0, NULL, 0, NULL, NULL)) return GetLastError();
    }
    BOOL remove = uninstall || strcmp(argv[1], "remove") == 0;
    typedef BOOL (WINAPI *InstallDevice)(HWND,HDEVINFO,PSP_DEVINFO_DATA,PSP_DRVINFO_DATA_W,DWORD,PBOOL);
    HMODULE newdev = NULL;
    InstallDevice install = NULL;
    if (!remove && !verify) {
        newdev = LoadLibraryExW(L"newdev.dll", NULL, LOAD_LIBRARY_SEARCH_SYSTEM32);
        if (!newdev) return GetLastError();
        install = (InstallDevice)GetProcAddress(newdev, "DiInstallDevice");
        if (!install) {FreeLibrary(newdev);return ERROR_PROC_NOT_FOUND;}
    }
    HDEVINFO set = SetupDiCreateDeviceInfoList(&display, NULL);
    if (set == INVALID_HANDLE_VALUE) {
        DWORD error = GetLastError();
        if (newdev) FreeLibrary(newdev);
        return error;
    }
    SP_DEVINFO_DATA device[adapterCount] = {0};
    BOOL created[adapterCount] = {FALSE};
    DWORD error = ERROR_SUCCESS;
    for (int i=0; i<adapterCount; i++) {
        if (i == centerIndex && !uninstall && !provisionCenter) continue;
        device[i].cbSize = sizeof(device[i]);
        if (SetupDiOpenDeviceInfoW(set, ids[i], NULL, 0, &device[i])) {
            WCHAR existing[128] = {0};
            DWORD type = 0, bytes = 0;
            if (!SetupDiGetDeviceRegistryPropertyW(set,&device[i],SPDRP_HARDWAREID,&type,
                    (BYTE*)existing,sizeof(existing),&bytes)) {error=GetLastError();break;}
            if (type != REG_MULTI_SZ || bytes < sizeof(hardware) || bytes > sizeof(existing) ||
                bytes % sizeof(WCHAR) || _wcsnicmp(existing, hardware, ARRAYSIZE(hardware)-1) ||
                existing[bytes/sizeof(WCHAR)-2] || existing[bytes/sizeof(WCHAR)-1]) {
                error = ERROR_INVALID_DATA; break;
            }
            if (remove) {
                if (!SetupDiCallClassInstaller(DIF_REMOVE,set,&device[i])) {error=GetLastError();break;}
                continue;
            }
            ULONG status = 0, problem = 0;
            CONFIGRET result = CM_Get_DevNode_Status(&status, &problem, device[i].DevInst, 0);
            if (result != CR_SUCCESS) {
                error = CM_MapCrToWin32Err(result, ERROR_GEN_FAILURE);
                break;
            }
            if ((status & DN_STARTED) && !(status & DN_HAS_PROBLEM)) continue;
            if (verify) {
                error = problem == CM_PROB_NEED_RESTART ? ERROR_SUCCESS_REBOOT_REQUIRED : ERROR_NOT_READY;
                break;
            }
            // A retry may find the registered node before its driver was bound.
            if ((status & DN_HAS_PROBLEM) && problem != CM_PROB_NOT_CONFIGURED &&
                problem != CM_PROB_FAILED_INSTALL && problem != CM_PROB_REINSTALL) {
                fwprintf(stderr, L"%ls has Device Manager problem %lu.\n", ids[i], problem);
                error = problem == CM_PROB_NEED_RESTART ? ERROR_SUCCESS_REBOOT_REQUIRED : ERROR_NOT_READY;
                break;
            }
        } else {
            error = GetLastError();
            if (verify || error != ERROR_NO_SUCH_DEVINST) break;
            error = ERROR_SUCCESS;
            if (remove) continue;
            if (!SetupDiCreateDeviceInfoW(set,ids[i],&display,descriptions[i],NULL,0,&device[i]) ||
                !SetupDiSetDeviceRegistryPropertyW(set,&device[i],SPDRP_HARDWAREID,(const BYTE*)hardware,sizeof(hardware)) ||
                !SetupDiCallClassInstaller(DIF_REGISTERDEVICE,set,&device[i])) {error=GetLastError();break;}
            created[i]=TRUE;
        }
        BOOL reboot=FALSE;
        if (!install(NULL,set,&device[i],NULL,0,&reboot)) {error=GetLastError();break;}
        if (reboot) {error=ERROR_SUCCESS_REBOOT_REQUIRED;break;}
    }
    // A successful binding can require a reboot before Windows starts the device.
    if (error && error != ERROR_SUCCESS_REBOOT_REQUIRED && !remove)
        for (int i=adapterCount-1;i>=0;i--) if (created[i] && !SetupDiCallClassInstaller(DIF_REMOVE,set,&device[i]))
            fwprintf(stderr,L"Rollback failed for %ls: %lu\n",ids[i],GetLastError());
    SetupDiDestroyDeviceInfoList(set);
    if (newdev) FreeLibrary(newdev);
    return error;
}
