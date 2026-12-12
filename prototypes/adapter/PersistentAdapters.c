#define UNICODE
#include <windows.h>
#include <setupapi.h>
#include <sddl.h>
#include <newdev.h>
#include <cfgmgr32.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <wchar.h>

static const GUID display = {0x4d36e968,0xe325,0x11ce,{0xbf,0xc1,0x08,0x00,0x2b,0xe1,0x03,0x18}};
static const WCHAR *const ids[] = {
    L"ROOT\\VRMWORKSPACE\\0000", L"ROOT\\VRMWORKSPACE\\0001", L"ROOT\\VRMWORKSPACE\\0002",
    L"ROOT\\VRMWORKSPACE\\0003", L"ROOT\\VRMWORKSPACE\\0004", L"ROOT\\VRMWORKSPACE\\0005",
    L"ROOT\\VRMWORKSPACE\\0006", L"ROOT\\VRMWORKSPACE\\0007", L"ROOT\\VRMWORKSPACE\\0008"
};
static const WCHAR *const descriptions[] = {
    L"VRM left adapter", L"VRM right adapter", L"VRM center adapter",
    L"VRM monitor 4 adapter", L"VRM monitor 5 adapter", L"VRM monitor 6 adapter",
    L"VRM monitor 7 adapter", L"VRM monitor 8 adapter", L"VRM monitor 9 adapter"
};
enum { adapterCount = ARRAYSIZE(ids), centerIndex = 2 };
static const WCHAR hardware[] = L"Root\\MttVDD\0";

enum { maintenanceSlots = 63, allSlots = (1u << adapterCount) - 1 };

static int manageAdapters(int argc, char **argv, BOOL changeState, BOOL setEnabled, BOOL legacy, unsigned selected)
{
    if (argc != 2) return ERROR_INVALID_PARAMETER;
    BOOL stageDriver = strcmp(argv[1], "provision-center") == 0;
    BOOL provisionCenter = stageDriver || strcmp(argv[1], "connect-owned") == 0;
    BOOL uninstall = strcmp(argv[1], "uninstall") == 0;
    BOOL verify = strcmp(argv[1], "verify-sides") == 0;
    if (!changeState && !verify && !provisionCenter && !uninstall && strcmp(argv[1], "install") && strcmp(argv[1], "remove"))
        return ERROR_INVALID_PARAMETER;
    if (stageDriver) {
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
    if (!remove && !verify && !changeState) {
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
    for (int i=0; i<adapterCount + legacy; i++) {
        int slotIndex = i == adapterCount ? centerIndex : i;
        if (!(selected & (1u << slotIndex)) && !remove) continue;
        if (i == centerIndex && !uninstall && !provisionCenter && !changeState) continue;
        if (i == centerIndex && setEnabled && legacy) continue;
        PCWSTR id = i < adapterCount ? ids[i] : L"ROOT\\DISPLAY\\0000";
        SP_DEVINFO_DATA legacyNode = {0};
        PSP_DEVINFO_DATA node = i < adapterCount ? &device[i] : &legacyNode;
        node->cbSize = sizeof(*node);
        if (SetupDiOpenDeviceInfoW(set, id, NULL, 0, node)) {
            WCHAR existing[128] = {0};
            DWORD type = 0, bytes = 0;
            if (!SetupDiGetDeviceRegistryPropertyW(set,node,SPDRP_HARDWAREID,&type,
                    (BYTE*)existing,sizeof(existing),&bytes)) {
                if (!error) error = GetLastError();
                if (changeState && !setEnabled) continue;
                break;
            }
            if (type != REG_MULTI_SZ || bytes < sizeof(hardware) || bytes > sizeof(existing) ||
                bytes % sizeof(WCHAR) || _wcsnicmp(existing, hardware, ARRAYSIZE(hardware)-1) ||
                existing[bytes/sizeof(WCHAR)-2] || existing[bytes/sizeof(WCHAR)-1]) {
                if (!error) error = ERROR_INVALID_DATA;
                if (changeState && !setEnabled) continue;
                break;
            }
            if (remove) {
                if (!SetupDiCallClassInstaller(DIF_REMOVE,set,&device[i])) {error=GetLastError();break;}
                continue;
            }
            if (changeState) {
                ULONG status, problem;
                CONFIGRET result = CM_Get_DevNode_Status(&status, &problem, node->DevInst, 0);
                if (result == CR_SUCCESS) {
                    if (setEnabled && problem == CM_PROB_DISABLED)
                        result = CM_Enable_DevNode(node->DevInst, 0);
                    if (!setEnabled && problem != CM_PROB_DISABLED)
                        result = CM_Disable_DevNode(node->DevInst, CM_DISABLE_PERSIST);
                }
                DWORD deviceError = CM_MapCrToWin32Err(result, ERROR_GEN_FAILURE);
                if (deviceError) {
                    if (!error) error = deviceError;
                    fwprintf(stderr, L"Could not %ls %ls (%lu).\n", setEnabled ? L"enable" : L"disable", id, deviceError);
                }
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
            if (changeState && GetLastError() == ERROR_NO_SUCH_DEVINST) continue;
            if (changeState && !setEnabled) {
                if (!error) error = GetLastError();
                continue;
            }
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

static int changeAdapterState(BOOL enable, BOOL legacy, unsigned selected)
{
    char *args[] = {"helper", "state"};
    int result = manageAdapters(2, args, TRUE, enable, legacy, selected);
    // Reopen the device set if a PnP transition interrupted shutdown. Nodes
    // already disabled are skipped when their status is queried again.
    for (unsigned attempt = 0; !enable && result == ERROR_GEN_FAILURE && attempt < 3; ++attempt) {
        Sleep(250u << attempt);
        result = manageAdapters(2, args, TRUE, enable, legacy, selected);
    }
    return result;
}

// SCM start arguments describe a single fixed adapter session. No executable,
// driver path or device ID comes from the requesting desktop process.
static DWORD adapterSession(DWORD argc, char **argv)
{
    if (argc != 5) return ERROR_INVALID_PARAMETER;
    char *end = NULL;
    DWORD pid = strtoul(argv[1], &end, 10);
    if (!pid || *end || strlen(argv[2]) != 32 || strspn(argv[2], "0123456789abcdef") != 32 ||
        (strcmp(argv[3], "legacy") && strcmp(argv[3], "owned")))
        return ERROR_INVALID_PARAMETER;
    BOOL legacy = !strcmp(argv[3], "legacy");
    unsigned long mask = strtoul(argv[4], &end, 10);
    if (*end || mask >= (1u << adapterCount) || !(mask & (1u << centerIndex)))
        return ERROR_INVALID_PARAMETER;
    HANDLE owner = OpenProcess(SYNCHRONIZE, FALSE, pid);
    if (!owner) return GetLastError();
    char name[96];
    snprintf(name, sizeof(name), "Global\\VRMAdapterSession-%lu-%s-ready", pid, argv[2]);
    HANDLE ready = OpenEventA(EVENT_MODIFY_STATE, FALSE, name);
    snprintf(name, sizeof(name), "Global\\VRMAdapterSession-%lu-%s-stop", pid, argv[2]);
    HANDLE stop = OpenEventA(SYNCHRONIZE, FALSE, name);
    HANDLE waits[] = {owner, stop};
    int code = ERROR_INVALID_HANDLE;
    if (ready && stop && WaitForMultipleObjects(2, waits, FALSE, 0) == WAIT_TIMEOUT) {
        unsigned unused = allSlots ^ mask;
        if (legacy) unused |= 1u << centerIndex;
        code = changeAdapterState(FALSE, FALSE, unused);
        if (!code) code = changeAdapterState(TRUE, legacy, mask);
        if (!code && WaitForMultipleObjects(2, waits, FALSE, 0) == WAIT_TIMEOUT) {
            char *install[] = {argv[0], legacy ? "install" : "connect-owned"};
            code = manageAdapters(2, install, FALSE, FALSE, FALSE, mask);
        }
        if (!code) {
            if (SetEvent(ready)) WaitForMultipleObjects(2, waits, FALSE, INFINITE);
            else code = GetLastError();
        }
        int cleanup = changeAdapterState(FALSE, legacy, mask);
        if (!code) code = cleanup;
    }
    if (stop) CloseHandle(stop);
    if (ready) CloseHandle(ready);
    CloseHandle(owner);
    return code;
}

#define SERVICE_NAME L"VrmDisplayAdapters"
static SERVICE_STATUS_HANDLE statusHandle;
static SERVICE_STATUS serviceStatus = {
    .dwServiceType = SERVICE_WIN32_OWN_PROCESS, .dwCurrentState = SERVICE_START_PENDING
};

static DWORD WINAPI serviceControl(DWORD control, DWORD type, void *data, void *context)
{
    return control == SERVICE_CONTROL_INTERROGATE ? NO_ERROR : ERROR_CALL_NOT_IMPLEMENTED;
}

static void WINAPI serviceMain(DWORD argc, char **argv)
{
    statusHandle = RegisterServiceCtrlHandlerExA("VrmDisplayAdapters", serviceControl, NULL);
    if (!statusHandle) return;
    serviceStatus.dwCurrentState = SERVICE_RUNNING;
    if (!SetServiceStatus(statusHandle, &serviceStatus)) return;
    DWORD result = adapterSession(argc, argv);
    serviceStatus.dwCurrentState = SERVICE_STOPPED;
    serviceStatus.dwWin32ExitCode = result ? ERROR_SERVICE_SPECIFIC_ERROR : NO_ERROR;
    serviceStatus.dwServiceSpecificExitCode = result;
    SetServiceStatus(statusHandle, &serviceStatus);
}

static DWORD configureService(BOOL remove, BOOL stage)
{
    WCHAR binary[MAX_PATH], command[MAX_PATH+16], source[MAX_PATH];
    UINT length = GetSystemDirectoryW(binary, MAX_PATH);
    if (!length || length >= MAX_PATH || wcscat_s(binary, MAX_PATH, L"\\VrmDisplayAdapterService.exe"))
        return ERROR_FILENAME_EXCED_RANGE;
    swprintf_s(command, ARRAYSIZE(command), L"\"%ls\" service", binary);
    SC_HANDLE manager = OpenSCManagerW(NULL, NULL, SC_MANAGER_CONNECT | (remove ? 0 : SC_MANAGER_CREATE_SERVICE));
    if (!manager) return GetLastError();
    DWORD result = ERROR_SUCCESS;
    SC_HANDLE service = OpenServiceW(manager, SERVICE_NAME, SERVICE_QUERY_STATUS | (remove ? DELETE : WRITE_DAC | SERVICE_CHANGE_CONFIG));
    if (!service && GetLastError() != ERROR_SERVICE_DOES_NOT_EXIST) { result = GetLastError(); goto done; }
    if (service) {
        SERVICE_STATUS status;
        if (!QueryServiceStatus(service, &status)) { result = GetLastError(); goto done; }
        if (status.dwCurrentState != SERVICE_STOPPED) { result = ERROR_SERVICE_ALREADY_RUNNING; goto done; }
    }
    if (remove) {
        if (service && !DeleteService(service)) { result = GetLastError(); goto done; }
        if (!DeleteFileW(binary) && GetLastError() != ERROR_FILE_NOT_FOUND) result = GetLastError();
        goto done;
    }
    length = GetModuleFileNameW(NULL, source, MAX_PATH);
    if (!length || length >= MAX_PATH) { result = ERROR_FILENAME_EXCED_RANGE; goto done; }
    if (stage) {
        WCHAR inf[MAX_PATH];
        wcscpy_s(inf, MAX_PATH, source);
        WCHAR *file = wcsrchr(inf, L'\\');
        if (!file || wcscpy_s(file+1, MAX_PATH-(file+1-inf), L"driver\\MttVDD.inf")) {
            result = ERROR_FILENAME_EXCED_RANGE; goto done;
        }
        if (!SetupCopyOEMInfW(inf, NULL, SPOST_PATH, 0, NULL, 0, NULL, NULL)) { result = GetLastError(); goto done; }
    }
    // Publish a complete replacement in the protected system directory. A failed
    // update must not leave the previous service image partially overwritten.
    WCHAR directory[MAX_PATH], temporary[MAX_PATH];
    if (!GetSystemDirectoryW(directory, MAX_PATH) || !GetTempFileNameW(directory, L"vrm", 0, temporary)) {
        result = GetLastError(); goto done;
    }
    // The build tree may have user-writable ACLs. Assign an administrator owner
    // and an explicit image DACL before publishing the executable under System32.
    PSECURITY_DESCRIPTOR imageSD = NULL;
    if (!ConvertStringSecurityDescriptorToSecurityDescriptorW(
            L"O:BAD:P(A;;FA;;;SY)(A;;FA;;;BA)(A;;FRFX;;;BU)", SDDL_REVISION_1, &imageSD, NULL)) {
        result = GetLastError(); DeleteFileW(temporary); goto done;
    }
    BOOL copied = CopyFileW(source, temporary, FALSE) &&
        SetFileSecurityW(temporary, OWNER_SECURITY_INFORMATION | DACL_SECURITY_INFORMATION |
                        PROTECTED_DACL_SECURITY_INFORMATION, imageSD);
    if (!copied) result = GetLastError();
    LocalFree(imageSD);
    if (!copied) { DeleteFileW(temporary); goto done; }
    if (!MoveFileExW(temporary, binary, MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH)) {
        result = GetLastError(); DeleteFileW(temporary); goto done;
    }
    if (!service) {
        service = CreateServiceW(manager, SERVICE_NAME, L"VRM virtual display adapters", WRITE_DAC | DELETE,
            SERVICE_WIN32_OWN_PROCESS, SERVICE_DEMAND_START, SERVICE_ERROR_NORMAL, command,
            NULL, NULL, NULL, NULL, NULL);
        if (!service) { result = GetLastError(); goto done; }
    } else if (!ChangeServiceConfigW(service, SERVICE_NO_CHANGE, SERVICE_DEMAND_START, SERVICE_NO_CHANGE,
                                     command, NULL, NULL, NULL, NULL, NULL, NULL)) {
        result = GetLastError(); goto done;
    }
    // Local interactive users may start/query a fixed session. Configuration,
    // deletion and DACL changes remain restricted to SYSTEM and administrators.
    PSECURITY_DESCRIPTOR sd = NULL;
    if (!ConvertStringSecurityDescriptorToSecurityDescriptorW(
            L"D:(D;;RP;;;NU)(A;;GA;;;SY)(A;;GA;;;BA)(A;;RPLC;;;IU)", SDDL_REVISION_1, &sd, NULL))
        result = GetLastError();
    else {
        if (!SetServiceObjectSecurity(service, DACL_SECURITY_INFORMATION, sd)) result = GetLastError();
        LocalFree(sd);
    }
done:
    if (service) CloseServiceHandle(service);
    CloseServiceHandle(manager);
    return result;
}

int main(int argc, char **argv)
{
    if (argc == 2 && !strcmp(argv[1], "service")) {
        SERVICE_TABLE_ENTRYA table[] = {{"VrmDisplayAdapters", serviceMain}, {NULL, NULL}};
        return StartServiceCtrlDispatcherA(table) ? 0 : GetLastError();
    }
    if (argc == 2 && (!strcmp(argv[1], "install-service") || !strcmp(argv[1], "install-service-owned")))
        return configureService(FALSE, !strcmp(argv[1], "install-service-owned"));
    if (argc == 2 && !strcmp(argv[1], "remove-service")) return configureService(TRUE, FALSE);
    if (argc == 2 && (!strcmp(argv[1], "disconnect") || !strcmp(argv[1], "disconnect-legacy")))
        return changeAdapterState(FALSE, !strcmp(argv[1], "disconnect-legacy"), allSlots);
    return manageAdapters(argc, argv, FALSE, FALSE, FALSE, maintenanceSlots);
}
