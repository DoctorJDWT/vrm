#define UNICODE
#include <windows.h>
#include <stdlib.h>
#include <wchar.h>

/* SW_DEVICE_CREATE_INFO and SwDeviceCreate from the Windows SDK.
   Resolve the two Cfgmgr32 exports at runtime for MinGW toolchain support. */
typedef struct {
    ULONG size;
    PCWSTR instance, hardwareIds, compatibleIds;
    const GUID *container;
    ULONG flags;
    PCWSTR description, location;
    const void *security;
} CreateInfo;

typedef struct {
    HANDLE ready;
    HRESULT status;
} Creation;

typedef void (CALLBACK *CreateCallback)(HANDLE, HRESULT, void *, PCWSTR);
typedef HRESULT (WINAPI *CreateDevice)(PCWSTR, PCWSTR, const CreateInfo *, ULONG,
    const void *, CreateCallback, void *, HANDLE *);
typedef void (WINAPI *CloseDevice)(HANDLE);

static void CALLBACK created(HANDLE device, HRESULT status, void *context, PCWSTR id)
{
    Creation *creation = context;
    creation->status = status;
    SetEvent(creation->ready);
}

int main(int argc, char **argv)
{
    if (argc != 2) return ERROR_INVALID_PARAMETER;
    HANDLE owner = OpenProcess(SYNCHRONIZE, FALSE, strtoul(argv[1], NULL, 10));
    if (!owner) return GetLastError();
    HMODULE module = LoadLibraryExW(L"cfgmgr32.dll", NULL, LOAD_LIBRARY_SEARCH_SYSTEM32);
    if (!module) return GetLastError();
    CreateDevice create = (CreateDevice)GetProcAddress(module, "SwDeviceCreate");
    CloseDevice close = (CloseDevice)GetProcAddress(module, "SwDeviceClose");
    if (!create || !close) return ERROR_PROC_NOT_FOUND;

    HANDLE devices[2] = {0};
    Creation creations[2] = {0};
    int result = 0;
    for (unsigned i = 0; i < 2; i++) {
        GUID container = {0xc8a27bce, 0xd7dc, 0x47c3, {0x97,0x14,0xb2,0xcd,0x84,0xfe,0x50,(BYTE)(0x72+i)}};
        /* SilentInstall | DriverRequired. The installed package matches MttVDD. */
        CreateInfo info = {sizeof(CreateInfo), i ? L"Right" : L"Left", L"MttVDD\0",
            NULL, &container, 0x0a, L"VRM temporary display adapter", NULL, NULL};
        creations[i].ready = CreateEventW(NULL, TRUE, FALSE, NULL);
        if (!creations[i].ready) { result = GetLastError(); break; }
        HRESULT hr = create(L"VRMTrial", L"HTREE\\ROOT\\0", &info, 0, NULL,
            created, &creations[i], &devices[i]);
        if (FAILED(hr)) { result = hr; break; }
        if (WaitForSingleObject(creations[i].ready, 45000) != WAIT_OBJECT_0) {
            result = ERROR_TIMEOUT;
            break;
        }
        if (FAILED(creations[i].status)) { result = creations[i].status; break; }
    }
    WCHAR stopName[64];
    swprintf(stopName, 64, L"Local\\VRMAdaptersStop-%lu", strtoul(argv[1], NULL, 10));
    HANDLE stop = OpenEventW(SYNCHRONIZE, FALSE, stopName);
    if (result == 0) {
        HANDLE waits[2] = {owner, stop};
        WaitForMultipleObjects(stop ? 2 : 1, waits, FALSE, INFINITE);
    }
    if (stop) CloseHandle(stop);
    for (int i = 1; i >= 0; i--) {
        if (devices[i]) close(devices[i]);
        if (creations[i].ready) CloseHandle(creations[i].ready);
    }
    CloseHandle(owner);
    return result;
}
