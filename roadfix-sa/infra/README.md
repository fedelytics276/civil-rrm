# infra

Infrastructure as code, Helm charts and policy checks for RoadFix SA.

Constraints every definition added here must satisfy:

- Encrypt data in transit (TLS between devices and the Platform and between components) and at rest, including the Audit_Log and backups (Requirement 17.5).
- Keep personal data, Raw_Imagery, Blurred_Imagery and Signals, with all backups and replicas, in South African regions only (Requirements 17.6, 28.8). CI runs data-residency policy checks against these definitions.
- Deploy each component independently and with redundancy sized for the availability targets: 99.5% for the Reporting_Service and 99% for the back-office modules (Requirements 19.1, 19.2).
