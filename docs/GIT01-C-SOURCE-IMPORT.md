# GIT01-C - Source import

## Development baseline

The material management implementation consists of twelve
Python files, imported from an existing OctoPrint installation.

The plugin metadata reports version 0.4.0.
The status endpoint reports version 0.5.0.
This discrepancy has deliberately not been changed.

The imported code is a development snapshot, not an
installable or production-ready plugin release.

## Architecture

- plugin/materialverwaltung.py: main OctoPrint plugin
- plugin/helpers/: material, calibration and gateway modules
- config/: public configuration templates
- scripts/: development utilities
- firmware/: separate reference printer maintenance

## Private configuration

Public URLs and machine-specific network values are supplied
through MV_* environment variables.

The Windows development helper loads them from an external
shared network.local.json file.

A future Linux deployment must explicitly provide the same
environment variables to the corresponding services.

Do not deploy the snapshot without configuring these variables.

The existing production installation has not been changed.

Gemini and Tavily credentials are read from private runtime
configuration files. No live credentials are distributed.

OneDrive is a private development convenience and is not
a requirement for users of the future plugin.

## External dependencies

- Python >= 3.9
- OctoPrint 2.0.2
- OctoPrint-SpoolManager 1.7.8
- Flask, Requests, Pillow, PyYAML and qrcode
- Linux filesystem and locking facilities
- CuraEngine and matching Cura resources

The current heat tower code references CuraEngine 4.13
and a previously prepared test slicing profile.
These resources and profile files are not included in this
source-only import.

A reproducible, licensed resource bundle and installer
must be prepared before public plugin release.

## Safety

The heat tower preparation remains an offline workflow.
No printer connection, heating, movement or firmware update
has been performed during source import.

Existing SHA256 dependencies between the heat tower modules
are preserved.

Python compilation is a syntax check, not a functional
or hardware compatibility test.

The authentication modules, configuration architecture,
external API dependencies and print safety constraints
require further testing before release.

## Publication

The future plugin is intended to be free and open source,
with voluntary financial support.

The final license and product name remain undecided.
AI-assisted development will be disclosed.

No installation release has been authorized.
