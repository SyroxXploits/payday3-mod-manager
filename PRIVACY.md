# Privacy

PAYDAY 3 Mod Manager does not include advertising, analytics, or maintainer-operated telemetry.

## Data stored locally

The manager stores profiles, settings, downloaded packages, deployment records, and recent multiplayer session details under `%APPDATA%\PD3ModManager`. A remembered Nexus Mods personal API key is encrypted for the current Windows account with Windows DPAPI before it is written to disk.

## Network connections

Network access occurs only for features that require it:

- ModWorkshop and Nexus Mods provide catalogue metadata, images, account validation, and requested downloads.
- A relay URL selected by the user receives the chosen display name, session code, readiness state, and shared-mod manifest hashes for multiplayer compatibility checks. It does not receive mod files or game traffic.
- Links opened in the browser are governed by the destination site's privacy policy.

The project maintainer does not receive data from the application unless the user chooses a relay operated by that maintainer or sends information in a support report.

## User control

Users can remove stored Nexus credentials with **Disconnect & forget**, delete local application data, or use the manager without connecting a Nexus account. Third-party services process requests under their own privacy policies.
