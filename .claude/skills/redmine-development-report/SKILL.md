---
name: redmine-development-report
description: Use when preparing a Portuguese development report (roteiro de desenvolvimento) for a Redmine delivery, merge request or follow-up correction.
---

# Prepare a Redmine development report

1. Identify the ticket, the delivery being documented and its intended QA reader. Check the referenced merge requests, components, changed behavior and actual verification evidence available for that delivery. Mark an unknown link, result or integration status as pending.
2. Group MRs that deliver one change. If a later correction has its own MR and the earlier delivery already has a report, write a separate correction report. Refer back to the earlier report or MR and describe the delta and its verification.
3. Fill the [Portuguese report template](templates/roteiro-de-desenvolvimento.md) in Portuguese. Give QA the observable behavior, useful reproduction conditions and pending checks. Attribute reported outcomes to their source. Label test execution, code review and unexecuted QA separately. Include only evidence safe for the ticket's audience.
4. Return the completed draft to the requester or save it at the requested destination. Publish to Redmine only on an explicit request to publish.
