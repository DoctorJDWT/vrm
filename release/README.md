# Build the Windows release

Build on Windows x64 with the .NET SDK specified in global.json, Python 3.12 with the Windows py launcher, uv 0.11.16, and x64 SignTool from the Windows SDK. Run from the repository root.

~~~powershell
.\release\Build-Release.ps1 -TestSigning
~~~

For a public build pass `-CertificateThumbprint` with the thumbprint of your trusted code-signing certificate in the build account's Personal certificate store. The private key must be available to SignTool. This path timestamps the signatures and verifies the installer against Windows trust policy. Test builds use a temporary non-exportable key, carry TEST in the filename and have an untrusted signature. The build removes that key after use.

The build downloads pinned inputs, verifies hashes and the driver catalog, publishes the compositor with .NET 10, installs hash-locked wheels into a private CPython distribution, runs the regression and payload smoke tests, then builds the Inno Setup installer and a separate qualification kit. Outputs and SHA-256 checksums are under `bin/releases`. The installer contains its offline VC++ prerequisite. Repair by rerunning the installer. Upgrades retain the same application ID.

CI runs the test build on Windows. To produce a public artifact, configure a Windows runner labeled `vrm-signing`, protect the `publisher` environment for trusted release tags, set its `VRM_CERTIFICATE_THUMBPRINT` variable and dispatch the workflow on a release tag with publisher signing selected. The workflow uploads build artifacts.

## Distribution inputs

The packaged driver comprises the catalog, INF and DLL from the AMD64 driver-only release 25.7.23. The upstream license at that release is MIT. The face detector has its own MIT notice. The installer includes those notices, wheel metadata and licenses, NuGet notices and the Python distribution's license files. The installed `components.json` lists versions, input hashes and payload file hashes. The VC++ Redistributable and Windows SDK components retain Microsoft's redistribution terms. The publisher must have the applicable Microsoft redistribution rights for public distribution. [Microsoft redistribution terms](https://learn.microsoft.com/en-us/cpp/windows/redistributing-visual-cpp-files)

The first Monitor or Hybrid mode launch requests one administrator approval to stage the packaged driver and install the demand-start VRM display service. The service connects the configured adapter slots for the lifetime of the workspace. An existing original adapter supplies Center when present. Monitor mode takes one output per adapter for the first six desktops. Later launches and layout changes reuse the installed adapters as a standard user. The uninstaller removes the display service and VRM-owned adapter IDs. Windows retains the shared driver-store package.

Follow the [physical-PC acceptance procedure](ACCEPTANCE.md) on the exact installer intended for distribution.

Each successful build writes its artifacts together under `bin/releases/<installer SHA-256>/`. The build-results JSON records regression output, the packaged runtime smoke test, display enumeration, and the hashes of the installer and component inventory. The qualification ZIP includes a copy. `Measure.cmd` verifies the installed files against that inventory before collecting frame measurements.

The installed-lifecycle CI job downloads that build on fresh Windows runners. It installs the EXE, checks the Start shortcuts and installed inventory, damages a shipped file, tests repair and profile retention, and checks uninstall. A second runner also provisions six real PnP device nodes, repeats provisioning, and checks their health and removal. Each runner records the installer hash. To repeat this check on a disposable clean Windows test machine, run `release/Test-InstalledRelease.ps1 -ReleaseDirectory <build-output-folder>` from an elevated PowerShell. Add `-ExerciseAdapters` for the device lifecycle. Physical display, webcam and reboot qualification use the separate acceptance procedure.

On November 30, 2026, both hosted Windows 26100 jobs passed for source `108ce8e` and TEST installer SHA-256 `7a4b79a6b096a131d9ea88b3a8388c35195a77ec4e07a530e50c41ade4121392`. After forced host termination, the installed watchdog restored the original 1024 × 768 mode from 1152 × 864 and cleared the recovery journal and RunOnce entry. The adapter job approved the verified driver catalog signer in that disposable VM, observed the same six instance IDs after repeat provisioning, verified removal on uninstall, and cleaned up the temporary approval. [Hosted build and installed lifecycle reports](https://github.com/DoctorJDWT/vrm/actions/runs/46446560840)
