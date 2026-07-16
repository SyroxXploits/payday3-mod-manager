# Code Signing Policy

Free code signing provided by [SignPath.io](https://about.signpath.io/), certificate by [SignPath Foundation](https://signpath.org/).

## Scope

This policy covers official `PAYDAY3ModManager.exe` release assets built from this repository. Downloaded mods, UE4SS, third-party tools, and user-imported packages are never signed as part of this project.

Current releases remain unsigned until the project is accepted by SignPath Foundation. After acceptance, signed releases will be identified in their release notes and verifiable with Windows Authenticode.

## Build and approval process

1. Release source is committed to the default branch and tagged.
2. GitHub Actions builds the executable on a clean Windows runner using the pinned build dependencies.
3. Automated tests must pass before the artifact is eligible for signing.
4. The designated approver reviews the source revision and signing request.
5. SignPath signs the approved artifact using its HSM-protected key.
6. The signed executable is verified, hashed, and attached to the matching GitHub release.

## Project roles

- Committer and reviewer: [SyroxXploits](https://github.com/SyroxXploits)
- Signing approver: [SyroxXploits](https://github.com/SyroxXploits)

Third-party contributions require maintainer review before merge. Repository and signing accounts must use multi-factor authentication.

See the [privacy policy](PRIVACY.md) and [security policy](SECURITY.md).
