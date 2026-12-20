# GeoForge GIS 4.1 / ClientCare 1.0

## Added
- Integrated ClientCare operations dashboard at `/clientcare`.
- Client CRM with email-consent flag.
- Sold-project registry linked to catalogue datasets.
- Scheduled and manual project QA checks with persistent reports.
- Revision queue with approval and resolution workflow.
- Project feedback follow-ups with tokenized feedback links and 1-5 ratings.
- Newsletter draft editor and explicitly confirmed SMTP campaign sends to opted-in contacts.
- Automation toggles and persistent activity stream.
- SMTP and public URL environment configuration.

## Verified
- Python modules compile successfully.
- FastAPI smoke tests passed for health, ClientCare page, feedback page, client/project registration, QA execution, revision approval and completion.

## Current limits
- QA is metadata and file-integrity focused, not a complete geospatial correctness validator.
- Revision execution is performed by the GIS operator; approval and completion are tracked separately.
- Automatic repair is a disabled control placeholder, not an active repair engine.
- Follow-up emails and newsletters require SMTP configuration.
- Authentication and role-based access control are not included. Keep this version local/private until these are implemented.
- The in-process scheduler is suitable for a single local instance; production should use a dedicated durable worker and Postgres/PostGIS.
