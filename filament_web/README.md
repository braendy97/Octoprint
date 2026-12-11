# FM03-FAST-B2-C

Standalone Flask WebApp using filament_core.

The existing page, CSS, QR rendering, image cleaning,
Gemini recognition and manufacturer research are reused.

The legacy OctoPrint transport and SpoolManager storage
are not used by the new application.

create_app(data_dir) explicitly initializes its own database.

Production access requires the subsequent HA ingress
deployment and access-control validation.

No production credentials belong in this repository.

Gemini and Tavily configuration files must be provided
separately in the protected runtime data directory.

The Linux research module retains the original POSIX
locking and credit ledger.

All current WebApp tests use temporary databases and
mock external recognition/research providers.

Printer dispatch, ASN integration and live Heat Tower
printing are intentionally excluded.
