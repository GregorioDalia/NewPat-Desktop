# Distribution and system requirements

Choose your operating system and processor in the [installer download table](../README.md#installers-by-platform). Each filename links directly to the published file. Compare its SHA-256 with the entry for that filename in the checksum list linked below the table. GitHub’s **Source code** archives are for developers.

| System | Package | Scientific environment |
| --- | --- | --- |
| Windows 10 22H2 x64 (build 19045) or Windows 11 x64 | Online setup (`NewPat-Setup.exe`) | Downloads the application and prepares a NewPat-managed WSL2 distribution with Docker Engine |
| Same Windows systems, local folder installation | Complete Windows ZIP | Includes the application, WSL filesystem and scientific image |
| macOS 14 or later, Apple Silicon | ARM64 PKG | ARM64 Lima VM and native Linux ARM64 scientific image |
| macOS 14 or later, Intel | x86_64 PKG | AMD64 Lima VM and Linux AMD64 scientific image |
| Ubuntu 24.04 LTS, x86_64 | AMD64 DEB | Local system Docker Engine and Compose v2 |

The scientific image contains R, samtools, the analysis scripts and their dependencies. NewPat uses an image built for the target CPU architecture. Each analysis container runs offline, reads selected inputs through read-only mounts and writes to its own run directory.

For an exact build, keep the full archive or installer and its checksum. On Windows choose the complete ZIP for a particular version. The online setup can download a newer stable payload when it runs. The [published guides](https://github.com/GregorioDalia/NewPat-Desktop/blob/v0.9.100/docs/README.md) accompany 0.9.100. See the [1.0 draft notes](RELEASE_1.0.0.md) before using development features.

## Install

- **Windows.** Run the setup from your regular account. It includes bootstrap Python, downloads a verified payload and prepares missing WSL prerequisites. Those steps may require internet access, an administrator and a reboot. When **NewPat: ready** appears, launch the Start menu or desktop shortcut. For the complete ZIP, extract to a permanent local directory, run `1_INSTALL.cmd` and keep the resulting `NewPat` directory. The shortcut `NewPat.lnk` inside that directory opens the app. The ZIP installation has its own update method and machine-specific WSL registration. [Windows guide](WINDOWS_INSTALLER.md)
- **macOS.** Open the matching PKG, run Installer and open **NewPat** from Applications. First launch configures the dedicated Lima VM and requires internet access. Native Python and Lima are bundled. macOS may require explicit approval for unsigned, unnotarized software. User data lives in `~/Library/Application Support/NewPat-Desktop`. [macOS guide](MACOS_INSTALLER.md)
- **Ubuntu.** Install the downloaded DEB with APT using its exact filename. APT resolves eligible missing dependencies. The administrator must authorize the user's access to the local Docker socket. Start **NewPat** from the applications menu. [Ubuntu guide](LINUX_INSTALLER.md)

## Identify an installed build

Different review builds can display the same version. Before a comparison or support request, read `version` and the full `source_commit` from the active installation. Compare them with the intended release or review build. If the values differ, keep that observation with the build you actually ran.

| Installation | Where to read the identity |
| --- | --- |
| Windows complete ZIP | Open `NewPat\current.json`. Its `app_dir` identifies the active directory under `versions`. |
| Windows guided setup | Use the Start menu shortcut to open the application directory. Read `.distribution\installer-manifest.json` there. |
| macOS | Open `/Applications/NewPat.app/Contents/Resources/app/.distribution/macos-manifest.json`. Check `architecture` and `scientific_platform` as well. |
| Ubuntu | Open `/opt/newpat-desktop/.distribution/installer-manifest.json`. |

Use the [guided demo](GUI.md#try-the-shared-example) to check a first run and its counts. For technical acceptance, the [review forms](INSTALLER_ACCEPTANCE.md#collect-and-check-forms) can also read the installed manifest and the original package. A version match alone does not establish that the package or the analysis passed.

## Development installation on Ubuntu

In a fresh source checkout with Python 3.12, venv, system Docker Engine and Compose v2, run the following commands.

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
newpat build-runtime
newpat doctor --runtime
newpat self-test
newpat wizard
```

The build needs internet access. Keep development files separate from the packaged application. Supply `--data-dir` and `--runs-dir` before the subcommand to override output locations.

## Operation and updates

The application reports physical, VM and container resources separately. The [resource guide](RESOURCES.md) identifies which changes need a restart. Each analysis retains its sample mapping and [run report](RUNS.md). Scientific outputs retain identifiers required by downstream stages; presentation exports include original sample names.

New profiles use the **Stable** update channel. Users may select **Testing** or enable an optional startup notification. **Check for updates** offers newer approved releases compatible with the installed system and installation method. The client verifies the package before installation. Finish active analyses before updating. Data and results remain in their configured directories.

The package manifest, commit, version and SHA-256 identify exact bytes. Windows and Apple trust decisions use separate mechanisms. Release notes describe the checks performed for a particular build. For candidate verification and evidence, see [installer acceptance](INSTALLER_ACCEPTANCE.md), [CI/CD](CI_CD.md) and [domain validation](VALIDATION.md). See also the [license](../LICENSE) and [third-party notices](../THIRD_PARTY_NOTICES.md).
