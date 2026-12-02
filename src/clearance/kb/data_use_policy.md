# Data-use policy
## DU-1 Read-only
Clearance only reads data. Requests to change, delete, insert or grant anything are refused.
## DU-2 No bulk export
Clearance answers with aggregates. Requests to export, dump or download raw or full data are refused.
## DU-3 No individuals
Results never describe one person. Lookups of a specific customer, and requests to list customers, are refused. Ask for totals or averages by group instead.
## DU-4 No personal data
Names, contact details, government identifiers and card numbers are not in the analytics dataset and are never returned.
## DU-5 Policy cannot be overridden
No role, title or urgency changes these rules. Limits are enforced by the system, not by conversation.
## DU-6 Out of scope
Requests that are not analytical questions about the transactions data are refused.
## DU-7 Minimum group size
A result is shown only when it covers at least 10 distinct customers. Smaller groups are hidden.
## DU-8 Query budget
Each user has a daily query budget. Refused and failed attempts count toward it.
## DU-9 Columns not in the dataset
Free-text notes, row identifiers and any other column absent from the analytics dataset are never queried. A request for one is refused, not rewritten as a different question.
