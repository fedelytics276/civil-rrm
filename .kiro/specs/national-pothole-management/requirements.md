# Requirements Document

## Introduction

RoadFix SA (working name) is a national pothole management platform for South Africa. It builds on SANRAL's Vala Zonke programme and gives SANRAL, the 9 provincial roads departments, the 8 metros and the district and local municipalities one shared register to report, verify, route, prioritise, fund, repair and prove the repair of potholes.

The user's primary objective is a **national pothole campaign** run jointly by the SANRAL Vala Zonke War Room and local government. The campaign must show identified potholes across the country and allow drill-down from National level to each of the 9 Provinces, then to each Metro, District and Local Municipality, and then to Urban Areas (cities and towns) versus Rural Areas. At every level the platform must show identified potholes, backlog, severity mix, repair status, SLA performance and budget versus spend.

The Platform has two detection pillars:

1. **Manual reporting** by citizens and officials through the mobile app, lite web app, WhatsApp, USSD and call centre (Requirements 4 and 5).
2. **Remote and passive detection**, which finds potholes without anyone stopping to report them. Sources are Waze for Cities alerts, fleet telematics shock events, insurer and e-hailing phone vibration events, vehicle-mounted camera (dashcam) edge AI and drone surveys. These sources produce Signals, not Incidents. A Fusion_Engine merges Signals by location, scores confidence and suggests a Severity, and a Triage_Officer confirms each candidate before repair work is dispatched (Requirements 20 to 28).

The remote detection pillar follows the design companion document "Design Thinking and Reference Architecture: Remote Pothole Detection Platform". That document defines the architecture principles AP-1 to AP-8 and the prototypes P1 to P6 referenced in the Traceability lines.

This document covers the Release 1 pilot scope: the "Must have" (M) items of the Business Requirements Specification (BRS v0.1), plus the remote detection items that the sponsor has added to the pilot (BR-1.7, BR-1.8 and BR-2.2, narrowed as described in Requirements 20 to 28). Each requirement references its source BRS ID (BR-x.y, NFR-x, BO-x) and, for remote detection, the design document principle (AP-x) or prototype (P-x). Remaining "Should" and "Could" items are listed under Later-Phase Scope and are not part of the pilot acceptance criteria. The BRS out-of-scope list is respected: full road rehabilitation project management, other road defects, adjudication and payment of damage claims, replacement of authority ERP, procurement or financial systems, and gravel road blading are excluded.

## Glossary

### Organisations, roles and users

- **Platform**: The RoadFix SA national pothole management system as a whole.
- **SANRAL**: South African National Roads Agency SOC Ltd, owner of national roads and national coordinator of the pothole campaign.
- **Vala_Zonke**: SANRAL's existing national pothole reporting and repair programme, which the Platform extends.
- **War_Room**: The SANRAL Vala Zonke national coordination centre that monitors all Authorities, resolves ownership disputes and receives escalations.
- **War_Room_Operator**: A user in the War_Room with national view, escalation and performance monitoring rights.
- **War_Room head**: The senior War_Room official who receives escalated ownership disputes (Requirement 6.10).
- **War_Room triage queue**: The War_Room work list of Incidents and Candidate_Incidents that need a manual decision, including Incidents flagged "unlocated", "ambiguous ownership" or "no road match", Candidate_Incidents flagged "no road match" (Requirement 24.6), and Incidents held because an Authority lacks mandatory SLA configuration.
- **War_Room escalation queue**: The War_Room work list of Incidents escalated under Requirement 8.4.
- **Authority**: A road-owning body: SANRAL, a provincial roads department, a metro road agency, a district municipality or a local municipality.
- **Head of department**: The senior official of an Authority (for example the provincial roads department head or the municipal director of roads) who receives second-level escalations (Requirement 8.3).
- **Triage_Officer**: An Authority user who verifies, merges, rejects and grades Incidents, and confirms or rejects Candidate_Incidents.
- **Roads_Manager**: An Authority user who plans and approves work, assigns teams or contractors and manages budget.
- **Inspector**: An independent field user who inspects completed repairs and signs off quality.
- **Contractor**: An accredited external party, or an in-house team, that executes repairs.
- **Accreditation**: The record that a Contractor is approved to carry out repairs, with an expiry date.
- **Platform_Administrator**: A user who manages users, roles, configuration, the Road_Ownership_Map and SLAs.
- **Auditor**: A read-only oversight user, including the Auditor-General.
- **Information_Officer**: The user responsible for POPIA compliance who approves Data Protection Impact Assessments and controls access to Raw_Imagery.
- **Model_Reviewer**: A member of the AI ethics and model review group who approves Detection_Model versions for release.
- **Drone_Operator**: A SACAA-certified drone service provider on the National_Drone_Panel that flies Flight_Requests and uploads imagery.
- **National_Drone_Panel**: The list of Drone_Operators contracted nationally to fly Flight_Requests for any Authority.

### Geography and roads

- **Geographic_Hierarchy**: The four-level reference structure National → Province → Municipality → Settlement_Area used for campaign aggregation and drill-down.
- **Province**: One of the 9 South African provinces.
- **Municipality**: A metropolitan, district or local municipality, as demarcated by the Municipal Demarcation Board.
- **Municipality_Type**: The classification of a Municipality as Metro, District or Local.
- **Settlement_Area**: The classification of a location within a Municipality as either Urban (city or town) or Rural.
- **Urban boundary**: The boundary that separates the Urban Settlement_Area from the Rural Settlement_Area of a Metro or Local Municipality.
- **Geographic_Unit**: Any single node of the Geographic_Hierarchy (the nation, a Province, a Municipality or a Settlement_Area within a Municipality).
- **Road_Segment**: A contiguous section of road with a single owning Authority, recorded in the Road_Ownership_Map.
- **Road_Ownership_Map**: The national geospatial dataset that records the owning Authority of each Road_Segment.
- **Unlocated**: The flag set on an Incident whose GPS location falls outside every Municipality boundary or inside more than one (Requirement 1.5).
- **Ambiguous ownership**: The flag set on a verified Incident when two or more Road_Segments with different owning Authorities are equally near (Requirement 6.3).
- **No road match**: The flag set on a verified Incident (Requirement 6.4), or on a Candidate_Incident that reaches the review threshold (Requirement 24.6), when no Road_Segment lies within 30 m.

### Reports, Incidents and lifecycle

- **Report**: A single pothole submission from one reporter through one channel.
- **Incident**: One physical pothole, made up of one or more merged Reports and, for remote detection, linked Signals.
- **Incident status**: One of received, verified, assigned, scheduled, repaired, closed or rejected.
- **Open Incident**: An Incident with status received, verified, assigned or scheduled (Requirement 5.1). The Public_Map uses a narrower definition (Requirement 14.1).
- **Reporting_Service**: The Platform component that receives Reports from the mobile app, lite web app, WhatsApp, USSD and call centre channels.
- **Field_App**: The offline-capable mobile application used by field supervisors, inspectors and contractors.
- **Dedup_Service**: The Platform component that merges Reports into Incidents.
- **Severity**: The standard grade of an Incident: Low, Medium, High or Critical (BR-2.4).
- **Risk_Score**: A numeric score from 0 to 100 that ranks an Incident for repair, calculated by the Risk_Engine.
- **Risk_Engine**: The Platform component that calculates Risk_Scores.
- **Routing_Engine**: The Platform component that assigns each verified Incident to its owning Authority.
- **SLA**: Service Level Agreement: a configured maximum duration, in elapsed calendar hours, for an Incident lifecycle step (acknowledgement, repair) per Severity and Authority.
- **SLA_Breach**: The condition where an Incident step has exceeded the SLA duration without completion.
- **Escalation_Service**: The Platform component that escalates Incidents whose SLA has been breached and unresolved ownership disputes.
- **Working day**: A calendar day other than a Saturday, a Sunday or a South African public holiday. Used for ownership dispute escalation (Requirement 6.10) and inspection overdue checks (Requirement 11.6).
- **Work package**: A group of 2 to 200 open Incidents of one Authority, within a chosen distance of each other, created by a Roads_Manager for joint planning (Requirement 9.6).
- **Work_Order**: An instruction to repair one or more Incidents, assigned to a Contractor.
- **Planned closure**: A lane or road closure recorded on a Work_Order with a Road_Segment, a start time and an end time (Requirement 10.11), published to Waze for Cities under Requirement 26.3.
- **Work_Order_Service**: The Platform component that creates, tracks and closes Work_Orders.
- **Repair_Evidence**: Before and after photos captured in-app with verified GPS location and timestamp.
- **Warranty_Period**: The period after repair during which a failed repair returns to the original Contractor at no cost (default 12 months).
- **QA_Service**: The Platform component that selects repairs for inspection and tracks warranty.
- **Inspection overdue**: The flag set on an Incident selected for inspection that has no inspection result 10 working days after Work_Order closure (Requirement 11.6).

### Finance, campaigns and dashboards

- **Financial year**: The budget year of an Authority: 1 April to 31 March for SANRAL and provincial roads departments, and 1 July to 30 June for municipalities.
- **Budget_Allocation**: The Rand amount an Authority assigns to pothole repair for a financial year.
- **Spend**: The Rand cost recorded against closed Work_Orders.
- **Finance_Module**: The Platform component that records Budget_Allocations, Spend and Detection_Costs.
- **Campaign**: A time-bound national pothole repair drive defined by the War_Room, with a geographic scope, a start date, an end date and targets, in which Authorities participate.
- **Campaign_Manager**: The Platform component that creates and administers Campaigns.
- **Campaign_Dashboard**: The Platform view that shows Campaign metrics for any Geographic_Unit with drill-down.
- **Campaign_Metrics**: The metric set shown per Geographic_Unit: identified Incidents, open backlog, Severity mix, repair status counts, SLA compliance rate, Budget_Allocation, Spend and cost per repair, plus the Detection_Coverage_Metrics.
- **Authority_Dashboard**: The Platform view of backlog, repair times, costs and Contractor performance for one Authority.
- **Public_Map**: The public web view of open and repaired Incidents and Authority performance, without personal data.
- **Notification_Service**: The Platform component that sends status messages to reporters.

### Audit and geospatial exchange

- **Audit_Log**: The tamper-evident, append-only record of every create, change, approval and payment action.
- **Geo_Parser**: The Platform component that parses GeoJSON (WGS84) files into Road_Segment and Geographic_Unit boundary records.
- **Geo_Printer**: The Platform component that formats Road_Segment and Geographic_Unit boundary records as GeoJSON (WGS84).

### Remote and passive detection

- **Signal**: A single machine-generated observation that a pothole may exist at a location, from one Signal_Source. A Signal is not an Incident until fused and confirmed (AP-3).
- **Signal_Source**: A registered origin of Signals. Signal_Source types are: Waze for Cities alert, fleet telematics shock event, phone vibration event (insurer or e-hailing partner app), Edge_Kit detection and drone detection.
- **Signal_Source status**: One of inactive, active, "degraded" or suspended. An active Signal_Source has been activated under Requirement 28.6. A Signal_Source is marked "degraded" when the Waze_Connector fails 3 consecutive retrievals or the source delivers no payload for 60 consecutive minutes during its active hours (Requirement 20.11), and the mark is removed on recovery (Requirement 20.12). A Signal_Source is suspended when its Data_Sharing_Agreement expires (Requirement 28.7).
- **Active hours**: The configured daily time window during which a Signal_Source is expected to deliver payloads, used for the "degraded" check in Requirement 20.11.
- **Platform Signal API specification**: The published Platform interface definition that sets the payload format, fields and authentication for partner telematics and vibration events and other Signal_Source submissions to the Ingestion_Gateway.
- **Ingestion identifier**: The unique identifier the Ingestion_Gateway returns when it accepts a payload (Requirement 20.1).
- **Source event identifier**: The identifier a Signal_Source assigns to each event it submits, used with the Signal_Source identifier to detect repeat submissions (Requirement 20.6).
- **Waze alert identifier**: The identifier Waze for Cities assigns to each driver alert, used by the Waze_Connector to skip alerts already retrieved (Requirement 20.2).
- **Pseudonymous device identifier**: The substitute identifier stored in place of device, phone, account, driver and vehicle identifiers on phone vibration and fleet telematics Signals. It stays the same for one source device for at most 24 hours and changes at least every 24 hours (Requirement 20.9).
- **Shock magnitude**: The size of the vertical acceleration recorded by a fleet telematics shock event or phone vibration event, in the unit defined in the Platform Signal API specification.
- **Partner_Credential**: The signed certificate or key issued to a Signal_Source (a partner feed, an Edge_Kit or a Drone_Operator) and used to authenticate every payload.
- **Ingestion_Gateway**: The secure API gateway that authenticates, rate-limits and accepts payloads from Signal_Sources.
- **Event_Bus**: The message bus on which the Ingestion_Gateway publishes accepted payloads and from which Platform components consume Signals (AP-4).
- **Signal_Parser**: The Platform component that parses accepted payloads into Signal records.
- **Signal_Printer**: The Platform component that formats Signal records in the Platform canonical Signal JSON schema.
- **Waze for Cities**: The Waze partner programme through which road authorities receive driver hazard alerts and publish closures and incidents to Waze and Google Maps drivers.
- **Waze_Connector**: The Platform component that retrieves alerts from the Waze for Cities partner feed and publishes pothole hazards and road closures back to Waze for Cities.
- **CIFS**: The Waze Closure and Incident Feed Specification used to publish hazards and closures to Waze for Cities.
- **Edge_Kit**: A vehicle-mounted camera with an on-device AI module that detects potholes and blurs faces and number plates before upload.
- **Detection**: A pothole found by a Detection_Model in an image or vibration record, carried into the Platform as a Signal.
- **Detection confidence**: An integer from 0 to 100, produced by a Detection_Model, that states how likely one Detection is to be a pothole. Distinct from the Confidence_Score of a Candidate_Incident.
- **Detection_Model**: A versioned machine-learning model that classifies, and where possible measures, potholes from images or vibration data.
- **Detection type**: The deployment target of a Detection_Model version: Edge_Kit or drone image processing (Requirement 25.11).
- **Model_Registry**: The Platform record of every Detection_Model version, its evaluation results and release status (candidate, approved or retired).
- **Model performance report**: The report of precision and recall per Detection_Model version, Signal_Source type and Settlement_Area type over the 30 days ending at the time of the request (Requirement 25.5).
- **Drift alert**: The alert raised when the 30-day precision of an approved Detection_Model version falls below the limits in Requirement 25.6.
- **Platform blurring evaluation set**: The fixed, versioned set of test frames containing faces and vehicle registration plates, used to measure blurring performance of each Edge_Kit software or Detection_Model version before release (Requirement 22.4).
- **Ground_Truth_Survey**: A field or manual survey of a defined route that records every pothole present, used to measure Detection_Model recall.
- **Flight_Request**: A Platform-generated request for a drone survey of a defined set of Road_Segments, with a trigger type ("scheduled", "post-storm", "low-confidence" or "repair audit"), a required completion date and a cost.
- **Flight_Request status**: The state of a Flight_Request: created, approved, offered, assigned, "completed" (Requirement 23.10), "overdue" (Requirement 23.11) or "no operator available" (Requirement 23.12).
- **Scheduled survey date**: The date a Roads_Manager sets for a recurring or one-off drone survey of a set of Road_Segments, with a required completion window of 1 to 90 days (Requirement 23.1).
- **Post-storm survey list**: The list of Road_Segments that an Authority configures for automatic drone survey after a SAWS heavy rainfall or flood warning (Requirement 23.2).
- **SACAA**: South African Civil Aviation Authority, which administers Part 101 of the Civil Aviation Regulations for drones.
- **VLOS**: Visual line of sight drone operation, where the remote pilot keeps the drone in direct sight.
- **BVLOS**: Beyond visual line of sight drone operation, which needs specific approval under SA-CATS 101.
- **SAWS**: South African Weather Service, the source of heavy rainfall and flood warnings.
- **Fusion_Engine**: The Platform component that merges Signals by location into Candidate_Incidents or existing Incidents, and calculates Confidence_Scores and suggested Severities.
- **Candidate_Incident**: A cluster of one or more Signals at one location that has not yet been confirmed as an Incident. The location of a Candidate_Incident is the GPS location of its first linked Signal.
- **Candidate_Incident state**: One of: open (accumulating Signals, below or at or above the review threshold); "confirmed" (an Incident was created under Requirement 24.8 or 24.10); "rejected" (Requirement 24.9); "expired" (Requirement 24.14); or "converted" (a Report turned the Candidate_Incident into an Incident under Requirement 24.13). Only open Candidate_Incidents receive new Signals.
- **Suggested Severity**: The Severity of Low, Medium, High or Critical calculated by the Fusion_Engine from measured area, depth and shock magnitude, or "not available" when no linked Signal provides these values (Requirement 24.4).
- **Confidence_Score**: An integer from 0 to 100, calculated by the Fusion_Engine, that states how likely a Candidate_Incident or Incident is to be a real pothole.
- **Review threshold**: The Confidence_Score at or above which a Candidate_Incident enters the remote verification queue (default 50).
- **Auto-verify threshold**: The Confidence_Score at or above which the Fusion_Engine creates a verified Incident awaiting officer confirmation, where auto-verification is enabled (default 90).
- **Remote verification queue**: The Triage_Officer work list, per Authority, of Candidate_Incidents awaiting confirmation or rejection and of Incidents marked "auto-verified, awaiting confirmation".
- **Auto-verification**: An optional, per-Authority setting under which the Fusion_Engine creates verified Incidents from Candidate_Incidents that reach the auto-verify threshold (Requirement 24.10). The Platform disables the setting automatically under Requirement 25.7.
- **Auto-verified, awaiting confirmation**: The mark on an Incident created by auto-verification until a Triage_Officer confirms it (Requirement 24.12). Incidents with this mark cannot be put on a Work_Order (Requirement 24.11).
- **Other road defect**: A rejection reason available only for Candidate_Incidents (Requirement 24.9), used when the Signals relate to a road defect other than a pothole. Such defects are out of scope.
- **Remotely detected Incident**: A verified Incident that had no linked Report at the time of verification.
- **Verified Campaign Incident**: A Campaign Incident that has reached status verified at any time, including Incidents now in status assigned, scheduled, repaired or closed (Requirement 27.1).
- **Field visit**: A Field_App record (arrival time or photo) linked to an Incident or its Candidate_Incident. Requirement 27.5 counts remote confirmations with no field visit timestamped before the confirmation.
- **Detection gap fraction**: The configured ratio (default 50%, allowed range 1% to 100%) of Rural to Urban remotely detected Incidents per 100 km of paved road below which a Municipality is flagged (Requirement 27.9).
- **Possible detection gap**: The flag set on a Metro or Local Municipality whose Rural detection density falls below the detection gap fraction of its Urban density during an active Campaign (Requirements 27.9 and 27.14).
- **Detection_Cost**: The Rand cost of detection attributed to one Signal_Source type, Authority and month.
- **Detection_Coverage_Metrics**: The detection metric set shown per Geographic_Unit on the Campaign_Dashboard (Requirement 27).
- **Raw_Imagery**: Drone or camera images before face and number-plate blurring.
- **Blurred_Imagery**: Images in which faces and vehicle registration plates have been blurred.
- **Raw_Imagery access approval**: A record, created by the Information_Officer, that names a user and a Raw_Imagery file or Flight_Request and allows that user to view the Raw_Imagery while it is retained (Requirement 28.3). The Information_Officer can revoke the approval.
- **DPIA**: Data Protection Impact Assessment under POPIA, required before each new Signal_Source type or sensor type is activated.
- **Data_Sharing_Agreement**: The signed agreement with a partner that supplies Signals, with a reference and an expiry date.

## Requirements

### Requirement 1: Geographic Hierarchy Reference Data

**User Story:** As a War_Room_Operator, I want every Incident placed in a consistent National → Province → Municipality → Settlement_Area hierarchy, so that campaign results can be aggregated and compared at every level.

Traceability: BR-3.1, BR-9.1, NFR-11

#### Acceptance Criteria

1. THE Platform SHALL maintain a Geographic_Hierarchy containing exactly 1 national node; 9 Province nodes as children of the national node; one node for every Metro, District and Local Municipality in the currently loaded Municipal Demarcation Board boundary dataset, each a child of exactly one Province; and exactly one Urban and exactly one Rural Settlement_Area node for each Metro and each Local Municipality.
2. THE Platform SHALL record exactly one Municipality_Type (Metro, District or Local) for each Municipality.
3. THE Platform SHALL record exactly one parent District Municipality for each Local Municipality, and the parent District Municipality SHALL belong to the same Province as the Local Municipality.
4. WHEN an Incident is created, THE Platform SHALL, within 60 seconds of creation, assign the Incident to exactly one Province, exactly one Metro or Local Municipality, and exactly one Settlement_Area. The assignment SHALL be based on the Incident GPS location: Urban if the location lies inside the Municipality's urban boundary, otherwise Rural.
5. IF an Incident GPS location falls outside every Municipality boundary or inside more than one Municipality boundary, THEN THE Platform SHALL flag the Incident as "unlocated", leave the Province, Municipality and Settlement_Area assignment empty, and place the Incident in the War_Room triage queue.
6. WHILE an Incident is flagged as "unlocated", THE Platform SHALL exclude the Incident from the Campaign_Metrics of every Geographic_Unit and show the count of unlocated Incidents separately to War_Room_Operators.
7. WHEN a War_Room_Operator assigns an unlocated Incident to a Metro or Local Municipality and a Settlement_Area, THE Platform SHALL set the Province from the selected Municipality, remove the "unlocated" flag, and record the War_Room_Operator, the Incident identifier and the assigned Geographic_Units in the Audit_Log.
8. WHEN a Platform_Administrator loads updated boundary data, THE Platform SHALL, within 24 hours of the load, re-assign the Geographic_Unit of every open Incident according to criteria 4 and 5. For each Incident whose assignment changes, THE Platform SHALL record the Incident identifier, the previous Geographic_Units and the new Geographic_Units in the Audit_Log. THE Platform SHALL leave the assignment of closed Incidents unchanged.
9. IF loaded boundary data would leave a Municipality without a parent Province, a Local Municipality without a parent District Municipality, or a Metro or Local Municipality without both an Urban and a Rural Settlement_Area, THEN THE Platform SHALL reject the entire load, keep the existing Geographic_Hierarchy unchanged, and return an error listing each failing Geographic_Unit identifier.

### Requirement 2: National Campaign Management

**User Story:** As a War_Room_Operator, I want to set up a national pothole campaign jointly with participating Authorities, so that SANRAL and local government work to shared targets and timelines.

Traceability: BO-1, BO-3, BR-9.1, Stakeholders (SANRAL / Vala Zonke War Room)

#### Acceptance Criteria

1. WHEN a War_Room_Operator submits a Campaign definition containing a name of 1 to 100 characters, a start date, an end date, a geographic scope of at least one Geographic_Unit and at least one target, THE Campaign_Manager SHALL create the Campaign with status "scheduled" if the start date is after the current date, or status "active" if the start date is on or before the current date, and record the creation in the Audit_Log.
2. THE Campaign_Manager SHALL allow a Campaign geographic scope of the whole nation, one or more Provinces, or one or more Municipalities. Each Municipality in the scope SHALL be a node of the Geographic_Hierarchy.
3. THE Campaign_Manager SHALL allow Campaign targets per Geographic_Unit in the Campaign geographic scope for the following measures: number of Incidents repaired (whole number from 1 to 1,000,000), median repair time per Severity (1 to 8,760 hours), and SLA compliance rate (0% to 100%, to one decimal place).
4. IF a Campaign definition has an end date earlier than the start date, a start date more than 365 days after the submission date, a missing name, a missing geographic scope, no targets, or a target value outside the ranges in criterion 3, THEN THE Campaign_Manager SHALL reject the Campaign definition, show an error message identifying each failing field, keep the values the War_Room_Operator entered for correction, and create no Campaign.
5. WHEN a Campaign is created, THE Campaign_Manager SHALL notify the Roads_Manager users of every Authority that owns at least one Road_Segment within the Campaign geographic scope, within 15 minutes of creation.
6. WHEN a Roads_Manager confirms participation of the Roads_Manager's Authority in a Campaign with status "scheduled" or "active", THE Campaign_Manager SHALL record the Authority as a Campaign participant with the confirmation date and record the confirmation in the Audit_Log.
7. WHILE a Campaign has status "active", THE Campaign_Manager SHALL include in the Campaign every Incident located within the Campaign geographic scope that either has a status other than "closed" or rejected on the Campaign start date, or was reported on or after the Campaign start date and on or before the Campaign end date.
8. WHEN the Campaign end date passes at 23:59:59 SAST, THE Campaign_Manager SHALL set the Campaign status to "closed" within 15 minutes, keep the Campaign_Metrics as they stood at 23:59:59 SAST on the end date, and stop adding Incidents to the Campaign.
9. WHEN the start date of a Campaign with status "scheduled" is reached at 00:00:00 SAST, THE Campaign_Manager SHALL set the Campaign status to "active" within 15 minutes.
10. IF a Roads_Manager attempts to confirm participation for an Authority that owns no Road_Segment within the Campaign geographic scope, or for a Campaign with status "closed", THEN THE Campaign_Manager SHALL reject the confirmation, show an error message indicating the reason, and leave the Campaign participant list unchanged.

### Requirement 3: Campaign Dashboard with Geographic Drill-Down

**User Story:** As a War_Room_Operator or municipal Roads_Manager, I want to drill down from the national picture to provinces, municipalities and urban versus rural areas, so that we can see where potholes are concentrated and where repair performance is falling behind.

Traceability: BR-9.1, BR-9.2, BR-7.1, BR-7.6, BO-3, NFR-3

#### Acceptance Criteria

1. WHEN a user opens the Campaign_Dashboard for a selected Campaign, THE Campaign_Dashboard SHALL display the Campaign_Metrics of the national node, calculated only from the Incidents included in that Campaign, together with the Campaign status (active or closed).
2. WHEN a user selects a Geographic_Unit that has child Geographic_Units on the Campaign_Dashboard, THE Campaign_Dashboard SHALL display the Campaign_Metrics of each child Geographic_Unit of the selected Geographic_Unit, and a navigation path back to each ancestor Geographic_Unit up to the national node.
3. WHEN a user selects a Province, THE Campaign_Dashboard SHALL display the child Municipalities in a Metro group and a District group, and SHALL list each Local Municipality under its parent District Municipality.
4. WHEN a user selects a Metro, District or Local Municipality, THE Campaign_Dashboard SHALL display the Campaign_Metrics for the Urban Settlement_Area and the Rural Settlement_Area of that Municipality separately, where the District Municipality values are the sums of the Urban and Rural values of its Local Municipalities.
5. THE Campaign_Dashboard SHALL display, for each displayed Geographic_Unit, the count of Campaign Incidents in each repair status: received, verified, assigned, scheduled, repaired and closed.
6. THE Campaign_Dashboard SHALL display the Severity mix as the count of open Campaign Incidents per Severity (Low, Medium, High, Critical), plus a separate count of open Campaign Incidents not yet graded.
7. THE Campaign_Dashboard SHALL display the SLA compliance rate as the number of Campaign Incidents repaired within the repair SLA for the Incident Severity, divided by the number of Campaign Incidents that are either repaired or marked with an SLA_Breach, expressed as a percentage to one decimal place; IF that divisor is zero, THEN THE Campaign_Dashboard SHALL display "no data" instead of a percentage.
8. THE Campaign_Dashboard SHALL display, for each Geographic_Unit, the Budget_Allocation and Spend in Rand, Spend as a percentage of Budget_Allocation to one decimal place, and average cost per repair as Spend divided by the number of Campaign Incidents with status repaired or closed; IF the Budget_Allocation or the repair count is zero, THEN THE Campaign_Dashboard SHALL display "no data" for the dependent value instead of a calculated figure.
9. FOR ALL Geographic_Units with child Geographic_Units, THE Campaign_Dashboard SHALL display count and Rand metrics for the parent that equal the sum of the same metrics across the child Geographic_Units (roll-up invariant), where a Province total equals the sum of its Metro and Local Municipalities (excluding District Municipalities to avoid double counting) and the national total equals the sum of the 9 Provinces plus a separately displayed "unlocated" count of Incidents flagged under Requirement 1.
10. THE Campaign_Dashboard SHALL display, for each Geographic_Unit and each Campaign target, the target value, the actual value and the variance as actual minus target in absolute terms and as a percentage of target; IF no target is set for a Geographic_Unit, THEN THE Campaign_Dashboard SHALL display "no target" in place of the target and variance.
11. THE Campaign_Dashboard SHALL display each displayed Geographic_Unit on a map, coloured on a scale of at least 5 bands by open backlog per 100 km of paved road, with a legend showing the numeric boundaries of each band; IF the paved road length of a Geographic_Unit is zero or unknown, THEN THE Campaign_Dashboard SHALL show that Geographic_Unit in a separate "no data" colour.
12. WHEN a user applies one or more filters for Authority, Severity, reported date range or road class, THE Campaign_Dashboard SHALL recalculate the Campaign_Metrics for every displayed Geographic_Unit using only the Campaign Incidents that match all applied filters, display the applied filters, and display zero counts for Geographic_Units with no matching Incidents.
13. WHILE the Platform holds up to 1,000,000 Incidents, THE Campaign_Dashboard SHALL display all Campaign_Metrics of any drill-down level within 5 seconds of the user selection for at least 95% of drill-down requests (NFR-3).
14. WHEN an Incident status changes, THE Campaign_Dashboard SHALL include the change in the displayed Campaign_Metrics within 15 minutes of the change, and SHALL display the date and time at which the displayed Campaign_Metrics were last updated.
15. IF a user with an Authority-scoped role selects a Geographic_Unit below Province level outside the user's Authority jurisdiction, THEN THE Campaign_Dashboard SHALL not display the Campaign_Metrics of that Geographic_Unit and SHALL display a message indicating that access is limited to the user's jurisdiction, while continuing to display national and provincial totals.
16. WHEN a user requests an export of the displayed Campaign_Metrics, THE Campaign_Dashboard SHALL produce a CSV file containing one row per displayed Geographic_Unit with the Geographic_Unit name, level, parent Geographic_Unit, every Campaign_Metric, the target, actual and variance values, the applied filters and the last-updated date and time, limited to the Geographic_Units the user is permitted to view.
17. IF the Campaign_Metrics for a selected Geographic_Unit cannot be retrieved, THEN THE Campaign_Dashboard SHALL display an error message indicating that the metrics are unavailable, keep the previously displayed Geographic_Unit and its metrics on screen, and allow the user to retry the selection.

### Requirement 4: Pothole Reporting

**User Story:** As a public reporter, I want to report a pothole quickly from a basic phone or without a smartphone, so that the pothole is recorded and fixed.

Traceability: BR-1.1, BR-1.2, BR-1.3, BR-1.6, NFR-2, NFR-3, NFR-5, NFR-9

#### Acceptance Criteria

1. WHEN a reporter submits a Report through the mobile app or lite web app with a GPS location and 1 to 5 photos, THE Reporting_Service SHALL create the Report and display a unique reference number to the reporter.
2. THE Reporting_Service SHALL accept an optional free-text description of 0 to 500 characters with each Report.
3. IF a mobile app or lite web app Report is submitted without a GPS location, without a photo, with more than 5 photos, with a photo that lacks an embedded GPS location or capture timestamp, or with a description longer than 500 characters, THEN THE Reporting_Service SHALL reject the Report without creating a reference number, display each failing field to the reporter, and keep the entered data on the device for correction.
4. WHILE the reporting device has no network connection, THE Reporting_Service SHALL store up to 20 submitted Reports on the device and show each stored Report to the reporter with the status "pending upload".
5. WHEN a reporter submits a Report over USSD, WhatsApp or the toll-free call centre, THE Reporting_Service SHALL create the Report with a location captured by the operator or shared through the channel, and return the reference number through the same channel.
6. THE Reporting_Service SHALL accept Reports without reporter registration.
7. WHERE a reporter is registered, THE Reporting_Service SHALL link the Report to the reporter account for status tracking and notifications.
8. WHEN a Report of up to 500 KB is submitted on a 3G connection, THE Reporting_Service SHALL display the reference number to the reporter within 3 seconds of submission for at least 95% of Reports.
9. WHEN a reporter submits a Report with photos through the mobile app or lite web app, THE Reporting_Service SHALL compress the Report, including all photos, to 500 KB or less before upload.
10. THE Reporting_Service SHALL accept, for mobile app and lite web app Reports, only photos captured through the in-app camera, each with the device GPS location and capture timestamp embedded.
11. THE Reporting_Service SHALL record the submission channel (mobile app, lite web app, WhatsApp, USSD or call centre) on each Report.
12. WHEN network connectivity returns to a device holding Reports with the status "pending upload", THE Reporting_Service SHALL upload each stored Report in submission order within 60 seconds and display the reference number of each uploaded Report to the reporter.
13. IF a reporter submits a Report while the device has no network connection and already holds 20 Reports with the status "pending upload", THEN THE Reporting_Service SHALL decline to store the new Report and display a message telling the reporter that the offline limit is reached, leaving the stored Reports unchanged.
14. IF a USSD, WhatsApp or call centre Report has no location captured by the operator or shared through the channel, THEN THE Reporting_Service SHALL not create the Report and SHALL tell the reporter, through the same channel, that a location is required.

### Requirement 5: Verification, De-duplication and Severity Grading

**User Story:** As a Triage_Officer, I want duplicate reports merged and each pothole graded on a standard scale, so that the backlog reflects real potholes and their seriousness.

Traceability: BR-2.1, BR-2.3, BR-2.4

#### Acceptance Criteria

1. WHEN a Report is received whose GPS location is less than or equal to the merge distance configured for the Authority (default 15 m, allowed range 1 m to 100 m) from the location of at least one open Incident, THE Dedup_Service SHALL merge the Report into the nearest such open Incident, link the reporter to that Incident and record the merge in the Audit_Log, where an open Incident is an Incident with status received, verified, assigned or scheduled, and the Incident location is the GPS location of the first Report of the Incident.
2. WHEN a Report is received whose GPS location is more than the configured merge distance from the location of every open Incident, THE Dedup_Service SHALL create a new Incident with status "received" and link the Report and its reporter to the new Incident. Where the Report also lies within the merge distance of a Candidate_Incident, the new Incident is created from that Candidate_Incident under Requirement 24.13.
3. FOR ALL sets of Reports, THE Dedup_Service SHALL produce the same set of Incidents, with the same linked Reports, when the same merge distance is applied again to the already-merged result (idempotence).
4. FOR ALL Incidents, THE Platform SHALL keep the count of linked Reports equal to the number of Reports merged into the Incident (invariant).
5. WHEN a Triage_Officer rejects an Incident with a rejection reason of "not a pothole", "duplicate" or "private property", THE Platform SHALL set the Incident status to "rejected", exclude the Incident from the open backlog, retain all linked Reports, record the rejection and reason in the Audit_Log, and send the reason to each linked registered reporter through the Notification_Service.
6. WHEN a Triage_Officer verifies an Incident with a Severity of Low, Medium, High or Critical, THE Platform SHALL set the Incident status to "verified", store the Severity on the Incident and record the verification and Severity in the Audit_Log.
7. WHEN a Triage_Officer merges two Incidents and selects one as the surviving Incident, THE Platform SHALL link all Reports and reporters of both Incidents to the surviving Incident, set the other Incident status to "rejected" with reason "duplicate", and record the merge in the Audit_Log.
8. IF a Triage_Officer submits a rejection without a rejection reason, or with a reason other than "not a pothole", "duplicate" or "private property", THEN THE Platform SHALL refuse the rejection, display an error indicating the missing or invalid reason, and leave the Incident status unchanged.
9. IF a Triage_Officer submits a verification without a Severity, or with a value other than Low, Medium, High or Critical, THEN THE Platform SHALL refuse the verification, display an error indicating the missing or invalid Severity, and leave the Incident status unchanged.

### Requirement 6: Road Ownership and Routing

**User Story:** As a War_Room_Operator, I want each pothole sent automatically to the authority that owns the road, so that no report is lost between SANRAL, provinces and municipalities.

Traceability: BR-3.1, BR-3.2, BR-3.3, BO-2

#### Acceptance Criteria

1. THE Platform SHALL hold a Road_Ownership_Map that records exactly one owning Authority for each Road_Segment, and SHALL reject any Road_Ownership_Map change that would leave a Road_Segment with zero or more than one owning Authority.
2. WHEN an Incident is verified, THE Routing_Engine SHALL, within 5 minutes of verification, assign the Incident to the owning Authority of the Road_Segment with the shortest distance to the Incident GPS location among Road_Segments within 30 m of that location, set the Incident status to "assigned" and record the assignment in the Audit_Log.
3. IF two or more Road_Segments with different owning Authorities lie at the same shortest distance (within 1 m of each other) from a verified Incident, THEN THE Routing_Engine SHALL leave the Incident unassigned and place the Incident in the War_Room triage queue marked as "ambiguous ownership".
4. IF no Road_Segment lies within 30 m of a verified Incident, THEN THE Routing_Engine SHALL leave the Incident unassigned and place the Incident in the War_Room triage queue marked as "no road match".
5. WHEN a War_Room_Operator assigns an Incident from the War_Room triage queue to an Authority, THE Platform SHALL assign the Incident to that Authority, remove the Incident from the War_Room triage queue, set the Incident status to "assigned" and record the assignment in the Audit_Log.
6. WHEN a Triage_Officer of the Authority currently assigned to an Incident disputes the ownership of the Incident, THE Platform SHALL record the dispute with the disputing Triage_Officer, a proposed owning Authority, a free-text reason of 1 to 500 characters and the creation timestamp, keep the Incident assigned to the current Authority until the dispute is resolved, and notify the War_Room within 15 minutes of dispute creation.
7. IF an ownership dispute is submitted without a proposed owning Authority, with a proposed owning Authority equal to the currently assigned Authority, without a reason, or for an Incident that already has an unresolved ownership dispute, THEN THE Platform SHALL reject the dispute with an error message identifying the failing condition and leave the Incident assignment unchanged.
8. WHEN a War_Room_Operator resolves an ownership dispute in favour of a different Authority, THE Platform SHALL reassign the Incident to that Authority, update the owning Authority of the Road_Segment matched in criterion 2 in the Road_Ownership_Map, notify both the previous and the new Authority, and record the Incident reassignment and the Road_Ownership_Map change as separate entries in the Audit_Log.
9. WHEN a War_Room_Operator resolves an ownership dispute by confirming the current Authority, THE Platform SHALL keep the Incident assignment and the Road_Ownership_Map unchanged, close the dispute, notify the disputing Authority and record the resolution in the Audit_Log.
10. IF an ownership dispute is unresolved 5 working days after its creation timestamp, where working days exclude Saturdays, Sundays and South African public holidays, THEN THE Escalation_Service SHALL escalate the dispute to the War_Room head and record the escalation in the Audit_Log.
11. THE Platform SHALL report the auto-assignment rate, per Authority and nationally, for a user-selected date range of Incident verification dates, as the number of verified Incidents assigned by the Routing_Engine that had no subsequent ownership change divided by the total number of Incidents verified in that range, expressed as a percentage to one decimal place.

### Requirement 7: GeoJSON Import and Export of Road Ownership and Boundaries

**User Story:** As a Platform_Administrator, I want to load and export road ownership and boundary data in GeoJSON, so that the map can be exchanged with SANRAL, provinces, metros and the Municipal Demarcation Board.

Traceability: BR-3.1, NFR-11

#### Acceptance Criteria

1. WHEN a Platform_Administrator submits a valid GeoJSON (RFC 7946, WGS84) file of up to 200 MB and up to 500,000 features, THE Geo_Parser SHALL parse each LineString or MultiLineString feature into a Road_Segment record and each Polygon or MultiPolygon feature into a Geographic_Unit boundary record.
2. IF a GeoJSON file fails RFC 7946 validation, or any feature has a geometry type other than LineString, MultiLineString, Polygon or MultiPolygon, or any feature has a coordinate outside longitude -180 to 180 or latitude -90 to 90, or any feature lacks a required property (identifier, owning Authority for Road_Segments, parent Geographic_Unit for boundaries), THEN THE Geo_Parser SHALL reject the whole file and return an error that lists the identifier and failure reason of each failing feature, up to the first 1,000 failing features, plus the total count of failing features.
3. IF a GeoJSON feature names an owning Authority that is not registered on the Platform, names a parent Geographic_Unit that does not exist in the Geographic_Hierarchy, or repeats an identifier already used by another feature in the same file, THEN THE Geo_Parser SHALL reject the whole file and return an error that lists the identifier and failure reason of each failing feature.
4. IF a GeoJSON file exceeds 200 MB or 500,000 features, THEN THE Geo_Parser SHALL reject the file before parsing and return an error that states the limit exceeded.
5. IF the Geo_Parser rejects a GeoJSON file, THEN THE Platform SHALL leave every existing Road_Segment record, Geographic_Unit boundary record and Road_Ownership_Map entry unchanged.
6. WHEN a Platform_Administrator requests a GeoJSON export of Road_Segment records or Geographic_Unit boundary records for the nation, a selected Geographic_Unit or a selected Authority, THE Geo_Printer SHALL produce a valid GeoJSON (RFC 7946, WGS84) file. The file SHALL contain every matching record, with the identifier and owning Authority for each Road_Segment and the identifier and parent Geographic_Unit for each boundary.
7. FOR ALL valid Road_Segment and Geographic_Unit boundary records, parsing then printing then parsing SHALL produce an equivalent set of records (round-trip property). Two record sets are equivalent when they contain the same record count, the same identifiers, the same property values and coordinates that are equal to within 0.0000001 degrees.
8. WHEN a Road_Ownership_Map import is applied, THE Platform SHALL record the following in the Audit_Log for each changed Road_Segment: the Road_Segment identifier, the previous owning Authority, the new owning Authority, the Platform_Administrator who applied the import and the timestamp.
9. WHEN a Road_Ownership_Map or Geographic_Unit boundary import is applied, THE Platform SHALL display to the Platform_Administrator the count of records added, changed and unchanged by the import.

### Requirement 8: SLA Monitoring and Escalation

**User Story:** As a War_Room_Operator, I want unacknowledged and overdue potholes escalated automatically, so that authorities that do not respond are held accountable.

Traceability: BR-3.4, BR-9.1, BO-3, NFR-13

#### Acceptance Criteria

1. THE Platform SHALL hold, per Authority, one acknowledgement SLA and one repair SLA for each Severity (Low, Medium, High, Critical), measured in elapsed calendar hours, with default repair SLAs of 72 hours for Critical, 168 hours (7 days) for High and 720 hours (30 days) for Medium.
2. IF an Incident assigned to an Authority has not been acknowledged by a Triage_Officer or Roads_Manager of that Authority within the acknowledgement SLA, measured from the time of assignment, THEN THE Escalation_Service SHALL, within 15 minutes of the SLA expiry, notify the Authority Roads_Manager, mark the Incident as escalated to the Roads_Manager, and record the escalation in the Audit_Log.
3. IF an Incident escalated to the Authority Roads_Manager remains unacknowledged for one further acknowledgement SLA period, THEN THE Escalation_Service SHALL, within 15 minutes of that period ending, notify the Authority head of department, mark the Incident as escalated to the head of department, and record the escalation in the Audit_Log.
4. IF an Incident escalated to the Authority head of department remains unacknowledged for one further acknowledgement SLA period, THEN THE Escalation_Service SHALL, within 15 minutes of that period ending, place the Incident in the War_Room escalation queue, notify the War_Room, and record the escalation in the Audit_Log.
5. IF an Incident has not reached the status "repaired" within the repair SLA for the Incident Severity, measured from the time the Incident was verified, THEN THE Platform SHALL mark the Incident with an SLA_Breach within 15 minutes of the SLA expiry and keep the SLA_Breach mark after the Incident is repaired, for use in the SLA compliance rate.
6. WHEN an Incident is marked with an SLA_Breach, THE Platform SHALL, within 15 minutes, add the Incident to the SLA breach list of the Campaign_Dashboard and of the Authority_Dashboard, showing the Incident reference number, owning Authority, Severity, Geographic_Unit and hours elapsed beyond the repair SLA, and SHALL remove the Incident from both lists when the Incident status changes to "repaired".
7. WHEN an Incident is reassigned to a different Authority, THE Escalation_Service SHALL cancel pending escalations to the previous Authority, restart the acknowledgement SLA from the reassignment time using the new Authority's acknowledgement SLA, and keep the repair SLA measured from the original verification time.
8. IF a Platform_Administrator saves an Authority SLA configuration that leaves the acknowledgement SLA or the Low repair SLA without a value, THEN THE Platform SHALL reject the configuration, keep the previously saved configuration, and display each missing SLA value. Missing Critical, High or Medium repair SLA values take the Platform defaults in Requirement 18.6, and an Authority that has never saved an acknowledgement SLA or Low repair SLA is handled by Requirement 18.7.

### Requirement 9: Risk-Based Prioritisation and Planning

**User Story:** As a Roads_Manager, I want a ranked repair list based on risk, so that our limited budget goes to the potholes that matter most.

Traceability: BR-4.1, BR-4.2, BO-9

#### Acceptance Criteria

1. WHEN an Incident is verified, THE Risk_Engine SHALL calculate, within 15 minutes of verification, an integer Risk_Score from 0 to 100 using Severity, traffic volume, road class, speed limit, proximity to schools, clinics and freight routes (each counted as present when it lies within the configured proximity distance, default 500 m, of the Incident location), and the number of linked Reports that record vehicle damage or an accident.
2. THE Risk_Engine SHALL use the factor weights that a Platform_Administrator configures for the owning Authority of the Incident, each weight being a value from 0 to 100, and SHALL use the Platform default factor weights for any Authority that has no configured weights.
3. FOR ALL pairs of Incidents identical in every factor except Severity, THE Risk_Engine SHALL assign a Risk_Score to the higher-Severity Incident greater than or equal to the Risk_Score of the lower-Severity Incident (monotonicity).
4. WHEN a factor input or a factor weight of a verified Incident changes, THE Risk_Engine SHALL recalculate the Risk_Score of the Incident within 15 minutes of the change and record the previous and new Risk_Score in the Audit_Log.
5. THE Platform SHALL display to each Roads_Manager a list of the Authority's open Incidents (status verified, assigned or scheduled) ranked by descending Risk_Score, with Incidents of equal Risk_Score ordered by earliest date reported.
6. WHEN a Roads_Manager selects between 2 and 200 open Incidents of the Roads_Manager's Authority that all lie within a Roads_Manager-specified distance of 50 m to 5,000 m of each other, THE Platform SHALL create a work package containing the selected Incidents.
7. IF a factor input (traffic volume, road class, speed limit or proximity data) is unavailable for a verified Incident, THEN THE Risk_Engine SHALL calculate the Risk_Score with that factor contributing 0, mark the Risk_Score as "partial", and display the missing factors next to the Incident in the Roads_Manager's ranked list.
8. IF a work package selection contains an Incident that is not open, belongs to another Authority, is already in another open work package, or lies outside the specified distance from any other selected Incident, THEN THE Platform SHALL reject the work package, identify each failing Incident to the Roads_Manager, and leave all selected Incidents unchanged.
9. IF a Platform_Administrator enters a factor weight outside the range 0 to 100 or a proximity distance outside the range 50 m to 5,000 m, THEN THE Platform SHALL reject the value with an error message identifying the invalid field and retain the previous configuration.

### Requirement 10: Work Orders and Repair Execution

**User Story:** As a Roads_Manager, I want to issue work orders to in-house teams or accredited contractors and have repairs evidenced, so that every repair is traceable and verifiable.

Traceability: BR-5.1, BR-5.2, BR-5.3, BR-5.4, BO-5, NFR-2, NFR-9

#### Acceptance Criteria

1. WHEN a Roads_Manager creates a Work_Order for 1 to 100 Incidents, or for a work package of 1 to 100 Incidents, THE Work_Order_Service SHALL create the Work_Order with status "open", assign the Work_Order to the selected in-house team or accredited Contractor, set each included Incident status to "scheduled", and record the creation in the Audit_Log.
2. IF a Roads_Manager assigns a Work_Order to a Contractor whose accreditation expiry date is earlier than the assignment date, or who has no accreditation record, THEN THE Work_Order_Service SHALL reject the assignment, display an error message indicating that the Contractor is not currently accredited, and leave the Work_Order and each included Incident unchanged.
3. WHILE the Field_App has no network connection, THE Field_App SHALL record, per Incident, the arrival time, repair method, materials, area repaired in square metres (0.01 to 1,000.00), crew and Repair_Evidence, store the records on the device, and synchronise the records to the Work_Order_Service within 5 minutes after connectivity returns.
4. IF a Work_Order close request lacks, for any Incident on the Work_Order, a before photo and an after photo each captured in-app with GPS location and timestamp, or has an after photo timestamp earlier than the before photo timestamp, or has a photo GPS location more than 30 m from the Incident location, THEN THE Work_Order_Service SHALL reject the close request, display an error message identifying each failing Incident and the failing evidence item, and keep the Work_Order status "open".
5. IF a Field_App user or Roads_Manager records a repair method that is not on the approved method list (based on Sabita and SANRAL guidelines), THEN THE Work_Order_Service SHALL reject the repair record, display an error message indicating that the method is not approved, and retain the previously stored repair record unchanged.
6. WHEN a Work_Order is closed with a temporary cold-mix repair method for an Incident, THE Work_Order_Service SHALL create a follow-up Incident for permanent repair at the same GPS location, with the same Severity and owning Authority as the original Incident and a link to the original Incident.
7. WHEN a Work_Order is closed, THE Work_Order_Service SHALL record the repair cost per Incident in Rand (0.00 to 9,999,999.99), set the Work_Order status to "closed", set each Incident status to "repaired", and record the closure in the Audit_Log.
8. IF a Roads_Manager includes in a Work_Order an Incident that is not assigned to the Roads_Manager's Authority, is not in status "verified" or "assigned", or is already on another open Work_Order, THEN THE Work_Order_Service SHALL reject the Work_Order creation, display an error message identifying each ineligible Incident, and create no Work_Order.
9. IF a Work_Order close request lacks a repair cost for any Incident or contains a repair cost outside 0.00 to 9,999,999.99 Rand, THEN THE Work_Order_Service SHALL reject the close request, display an error message identifying each failing Incident, and keep the Work_Order status "open".
10. IF synchronisation of Field_App records fails, THEN THE Field_App SHALL retain every unsynchronised record on the device, display the count of unsynchronised records to the user, and retry synchronisation at least every 5 minutes while a network connection is available.
11. WHERE a repair needs a lane or road closure, THE Work_Order_Service SHALL record on the Work_Order a planned closure with a Road_Segment, a start time and an end time, validated under Requirement 26.10 and published to Waze for Cities under Requirement 26.3.

### Requirement 11: Quality Assurance and Warranty

**User Story:** As an Inspector, I want a sample of repairs and all high-risk repairs inspected, and failed repairs returned to the original contractor, so that potholes are fixed once.

Traceability: BR-6.1, BR-6.2, BO-4

#### Acceptance Criteria

1. WHEN a Work_Order is closed, THE QA_Service SHALL select every repaired High and Critical Incident on the Work_Order for independent inspection, and SHALL select each repaired Low and Medium Incident separately with a probability equal to the Authority's configured inspection sample rate (default 10%, allowed range 0% to 100%). Across 1,000 or more Low and Medium repairs of one Authority, the share selected SHALL fall within 3 percentage points of the configured rate.
2. WHEN a Work_Order is closed, THE QA_Service SHALL set each repaired Incident that was not selected for inspection to status "closed" and start its Warranty_Period on the Work_Order closure date.
3. WHEN an Inspector passes an inspection, THE QA_Service SHALL set the Incident status to "closed", start the Warranty_Period on the date of the pass decision, and record the Inspector, the result and the date in the Audit_Log.
4. WHEN an Inspector fails an inspection, THE QA_Service SHALL require a failure reason and at least one photo captured in-app with GPS location and timestamp. THE QA_Service SHALL then reopen the Incident with status "assigned" to the original Contractor at a repair cost of R0 and record the failure in the Audit_Log.
5. IF a user tries to record an inspection result for a repair done by the Contractor or in-house team that the user belongs to, THEN THE QA_Service SHALL reject the inspection result, leave the Incident status unchanged and show an error message saying the Inspector is not independent of the repair.
6. IF an Incident selected for inspection has no recorded inspection result 10 working days after the Work_Order closure date, THEN THE QA_Service SHALL notify the Authority Roads_Manager and mark the Incident as "inspection overdue" on the Authority_Dashboard.
7. WHEN a new Incident is created within the Authority's configured merge distance of a closed Incident whose Warranty_Period has not expired, THE QA_Service SHALL link the new Incident to the original repair, assign the new Incident to the original Contractor and record the repair cost of the new Incident as R0. The Warranty_Period expires at its start date plus the Warranty_Period configured when it started (default 12 months, allowed range 1 to 60 months). If more than one such repair qualifies, the most recent one applies.
8. THE QA_Service SHALL report the warranty failure rate per Authority, per Contractor and per Geographic_Unit for a selected date range. The rate is the number of repairs with at least one Incident linked under criterion 7 during their Warranty_Period, divided by the number of repairs whose Warranty_Period started in that date range, expressed as a percentage to one decimal place.

### Requirement 12: Budget and Spend Tracking

**User Story:** As a Roads_Manager or War_Room_Operator, I want to record pothole budgets and see spend against budget at every level, so that we can target limited funds and show value for money.

Traceability: BR-7.1, BR-7.6, BO-5, BO-9

#### Acceptance Criteria

1. WHEN a Roads_Manager records a Budget_Allocation for a financial year, THE Finance_Module SHALL store the Budget_Allocation in Rand, to 2 decimal places, against the Roads_Manager's Authority and the financial year, and SHALL record the previous value, the new value and the actor in the Audit_Log.
2. WHERE a Roads_Manager splits a Budget_Allocation across Geographic_Units, THE Finance_Module SHALL store each Geographic_Unit amount against a Geographic_Unit within the Authority jurisdiction, with the sum of the Geographic_Unit amounts less than or equal to the Authority Budget_Allocation for the same financial year.
3. IF a Budget_Allocation amount is outside R0.01 to R999,999,999,999.99, names a Geographic_Unit outside the Authority jurisdiction, or has Geographic_Unit amounts whose sum exceeds the Authority Budget_Allocation for the same financial year, THEN THE Finance_Module SHALL reject the Budget_Allocation with an error message that names each failing value, and SHALL keep the previously stored Budget_Allocation unchanged.
4. WHEN a Work_Order is closed, THE Finance_Module SHALL add the recorded repair cost of each Incident (R0.00 to R9,999,999.99 per Incident, with R0.00 for warranty rework) to the Spend of the Authority, and of the Geographic_Unit of the Incident, for the financial year that contains the Work_Order closure date. Financial years run 1 April to 31 March for SANRAL and provincial roads departments, and 1 July to 30 June for municipalities.
5. WHEN a Work_Order is closed, THE Finance_Module SHALL show the updated Spend, Budget_Allocation and Spend as a percentage of Budget_Allocation for the Authority and each affected Geographic_Unit within 15 minutes of the closure.
6. THE Finance_Module SHALL report, per Authority, per Contractor and per Geographic_Unit for a chosen financial year, the cost per repair as Spend divided by the number of repaired Incidents with a repair cost above R0.00, and the cost per square metre as Spend divided by the total area repaired in square metres, each rounded to 2 decimal places. Where the divisor is zero, the Finance_Module SHALL show the value as "not available".
7. IF Spend for an Authority in a financial year first exceeds 90% of the Budget_Allocation for that financial year, THEN THE Finance_Module SHALL send one alert to the Authority Roads_Manager and the War_Room within 15 minutes, stating the Authority, the financial year, the Spend, the Budget_Allocation and the percentage used.
8. IF a Work_Order is closed for an Authority that has no Budget_Allocation for the financial year of the closure date, THEN THE Finance_Module SHALL still record the Spend, show Spend as a percentage of Budget_Allocation as "not available", and flag the Authority as "no budget recorded" to the Authority Roads_Manager and the War_Room.
9. FOR ALL Authorities and financial years, THE Finance_Module SHALL keep the sum of Spend across the Authority's Geographic_Units equal to the sum of recorded repair costs on the Authority's Work_Orders closed in that financial year (invariant).

### Requirement 13: Reporter Notifications

**User Story:** As a registered reporter, I want to be told when my pothole report progresses, so that I know it is being dealt with.

Traceability: BR-8.1, BO-8

#### Acceptance Criteria

1. WHEN the status of an Incident changes to received, verified, assigned, scheduled, repaired or closed, THE Notification_Service SHALL send each registered reporter linked to the Incident (including reporters linked by a Dedup_Service or Triage_Officer merge) one notification containing the reporter's Report reference number, the new status and the date of the status change.
2. WHEN an Incident is rejected, THE Notification_Service SHALL send each registered reporter linked to the Incident one notification containing the reporter's Report reference number and the rejection reason ("not a pothole", "duplicate" or "private property").
3. THE Notification_Service SHALL send each status and rejection notification within 15 minutes of the time the status change is recorded on the Platform.
4. THE Notification_Service SHALL send each notification through the submission channel recorded on the registered reporter's most recent Report linked to the Incident.
5. IF a registered reporter has more than one Report linked to the same Incident, THEN THE Notification_Service SHALL send that reporter exactly one notification per Incident status change.
6. IF a notification cannot be delivered, THEN THE Notification_Service SHALL retry delivery up to 3 times within 60 minutes of the status change, record the final delivery outcome against the Incident, and leave the Incident status unchanged.
7. THE Notification_Service SHALL exclude from every notification the names, contact details and account identifiers of any reporter other than the recipient.

### Requirement 14: Public Map

**User Story:** As a citizen, I want to see open and repaired potholes and how each authority is performing, so that I can trust that reports are acted on.

Traceability: BR-8.2, BO-8, NFR-6, NFR-8

#### Acceptance Criteria

1. THE Public_Map SHALL display each Incident with status verified, assigned or scheduled as open, and each Incident that reached status repaired or closed in the previous 12 months as repaired, showing for each Incident its GPS location, Severity, current status and the date of its first linked Report.
2. THE Public_Map SHALL exclude Incidents with status received, rejected Incidents and Incidents flagged as "unlocated".
3. THE Public_Map SHALL display, for each Authority and for each Geographic_Unit, the open backlog as the count of open Incidents, the median repair time as the median duration from Incident creation to status repaired for Incidents repaired in the previous 12 months, and the SLA compliance rate as the percentage of those Incidents repaired within the repair SLA for the Incident Severity.
4. THE Public_Map SHALL exclude reporter names, contact details, account identifiers and the submission channel of each Report.
5. IF a photo has not been confirmed by a Triage_Officer as containing no identifiable persons and no vehicle registration plates, THEN THE Public_Map SHALL exclude the photo.
6. THE Public_Map SHALL make every Public_Map page and feature available without sign-in or reporter registration.
7. WHEN an Incident status changes, THE Public_Map SHALL show the new status and the updated Authority and Geographic_Unit metrics within 15 minutes of the change.
8. THE Public_Map SHALL meet WCAG 2.1 Level AA success criteria on every Public_Map page.

### Requirement 15: Authority Dashboard

**User Story:** As a Roads_Manager, I want a dashboard for my authority, so that I can manage backlog, repair times, costs and contractor performance.

Traceability: BR-9.2

#### Acceptance Criteria

1. WHEN a Roads_Manager opens the Authority_Dashboard, THE Authority_Dashboard SHALL display, for the Roads_Manager's own Authority and for the current financial year by default: the count of open Incidents per Severity (Low, Medium, High, Critical); the median repair time in hours per Severity, measured from the time an Incident is verified to the time its status is set to "repaired"; the SLA compliance rate, as the percentage of Incidents repaired within the repair SLA for their Severity; Spend and Budget_Allocation in Rand, and Spend as a percentage of Budget_Allocation; and the average cost per repair in Rand, as Spend divided by the number of Incidents set to "repaired" in the period.
2. WHEN a Roads_Manager opens the Authority_Dashboard, THE Authority_Dashboard SHALL list every Contractor (in-house team or accredited Contractor) that received at least one Work_Order from the Authority in the displayed period, with, for each Contractor: the number of Incidents set to "repaired"; the median repair time in hours; the warranty failure rate, calculated as defined in Requirement 11.8; and the average cost per repair in Rand.
3. WHEN a Roads_Manager opens the Authority_Dashboard, THE Authority_Dashboard SHALL display, for each active Campaign in which the Authority is a recorded participant, each Campaign target for the Authority's Geographic_Units next to the actual value and the variance, and the Authority's rank among all participating Authorities by SLA compliance rate, where rank 1 is the highest rate.
4. THE Authority_Dashboard SHALL reflect Incident status changes, Work_Order closures and Budget_Allocation changes within 15 minutes of the change.
5. IF a user without War_Room_Operator, Auditor or Platform_Administrator rights requests the Authority_Dashboard of an Authority other than the user's own, THEN THE Platform SHALL deny the request, display an error indicating insufficient access, and show none of that Authority's data.
6. IF a metric on the Authority_Dashboard has no qualifying Incidents or Work_Orders in the displayed period, THEN THE Authority_Dashboard SHALL show a "no data" indicator for that metric instead of a zero value.

### Requirement 16: Audit Trail

**User Story:** As an Auditor, I want an immutable record of every action, so that the Auditor-General can verify value for money and compliance.

Traceability: BR-9.4, NFR-10

#### Acceptance Criteria

1. WHEN a user or Platform component creates, changes, deletes, approves or pays a record, THE Audit_Log SHALL record one entry before the Platform confirms the action to the actor. The entry SHALL contain the actor (the user account identifier, or the name of the Platform component), the action type (create, change, delete, approve or pay), the record identifier, the previous value (empty for a create), the new value (empty for a delete) and a timestamp in SAST to the nearest second.
2. THE Audit_Log SHALL chain each entry to the previous entry with a cryptographic hash, so that the integrity check in criterion 3 detects any altered, removed or inserted entry.
3. WHEN an Auditor runs an integrity check, THE Audit_Log SHALL report whether the hash chain is intact and the number of entries checked. If the chain is broken, the report SHALL also give the identifier and timestamp of the first broken entry.
4. THE Audit_Log SHALL retain each entry for at least 5 years from the entry timestamp and SHALL NOT allow any entry younger than 5 years to be removed.
5. THE Platform SHALL grant Auditors read-only access to Incidents, Work_Orders, Budget_Allocations, Spend, repair costs and the Audit_Log.
6. IF the Audit_Log cannot record the entry for a create, change, delete, approve or pay action, THEN THE Platform SHALL reject the action, leave the affected record unchanged and show the actor an error message stating that the action was not saved.
7. IF any user, including a Platform_Administrator, or any Platform component attempts to change or delete an existing Audit_Log entry, THEN THE Audit_Log SHALL reject the attempt, leave the entry unchanged and record the rejected attempt as a new entry with the actor and a timestamp.
8. IF an Auditor attempts to create, change, delete, approve or pay an Incident, Work_Order, Budget_Allocation or Spend record, THEN THE Platform SHALL reject the attempt, leave the record unchanged and record the rejected attempt in the Audit_Log.

### Requirement 17: Access Control, Security and Data Residency

**User Story:** As a Platform_Administrator, I want role-based, secure access with personal data kept in South Africa, so that the Platform complies with POPIA and protects government and citizen data.

Traceability: NFR-7, NFR-8, User roles

#### Acceptance Criteria

1. THE Platform SHALL provide the roles public reporter, Triage_Officer, Roads_Manager, Inspector, Contractor, War_Room_Operator, Auditor and Platform_Administrator, with these permission sets: public reporter submits Reports and views the status of the reporter's own linked Reports; Triage_Officer verifies, merges, rejects and grades Incidents and disputes Incident ownership; Roads_Manager creates and assigns Work_Orders, records Budget_Allocations and confirms Campaign participation; Inspector records inspection results for repairs selected by the QA_Service; Contractor views and updates only the Work_Orders assigned to the Contractor and submits Repair_Evidence for them; War_Room_Operator creates Campaigns, resolves ownership disputes and receives escalations; Auditor has the read-only access defined in Requirement 16; Platform_Administrator manages users, roles, configuration, the Road_Ownership_Map and SLAs. The remote detection roles Drone_Operator, Information_Officer and Model_Reviewer are defined in Requirement 28.1.
2. THE Platform SHALL limit each Authority user (Triage_Officer and Roads_Manager) to viewing and changing the Incidents, Work_Orders and Budget_Allocations of the user's own Authority.
3. THE Platform SHALL grant War_Room_Operators read access to the Incidents, Work_Orders, Budget_Allocations and Spend of all Authorities.
4. WHEN a user with any role other than public reporter signs in, THE Platform SHALL require successful multi-factor authentication before granting access to any Platform function.
5. THE Platform SHALL encrypt all data in transit between user devices (including the Field_App) and the Platform and between Platform components, and SHALL encrypt all stored data at rest, including the Audit_Log and backups.
6. THE Platform SHALL store personal data (reporter names, contact details, account identifiers, and photos that show identifiable persons or vehicle registration plates), including all backups and replicas of that data, only in data centres located in South Africa.
7. IF a user requests to view or change an Incident, Work_Order, Budget_Allocation, configuration value or user account that is outside the user's role permission set or Authority scope, THEN THE Platform SHALL deny the request, return no content of the requested record, leave the record unchanged, display an error indicating insufficient permission, and record the denied attempt in the Audit_Log.
8. IF a user with any role other than public reporter fails multi-factor authentication, THEN THE Platform SHALL deny the sign-in, and after 5 consecutive failed attempts SHALL block sign-in for that account for 15 minutes and record the block in the Audit_Log.
9. WHEN a Platform_Administrator assigns, changes or revokes a user's role or Authority, THE Platform SHALL enforce the new permissions on every request from that user made more than 5 minutes after the change and record the change, with the previous and new role and Authority, in the Audit_Log.

### Requirement 18: Configuration without Code Changes

**User Story:** As a Platform_Administrator, I want to configure SLAs, severity rules, rates and workflows per authority, so that each authority can be onboarded without software changes.

Traceability: NFR-13, BR-2.1, BR-6.1, BR-6.2

#### Acceptance Criteria

1. THE Platform SHALL allow a Platform_Administrator to configure the following values per Authority through the Platform user interface, with no software deployment: the acknowledgement SLA, the repair SLA for each Severity (Low, Medium, High, Critical), the merge distance, the inspection sample rate, the Warranty_Period and the Risk_Score factor weights.
2. WHEN a Platform_Administrator saves a valid configuration change, THE Platform SHALL apply the new value to every Incident and Work_Order created for that Authority starting no later than 5 minutes after the save is confirmed.
3. IF a configuration value is outside its allowed range, THEN THE Platform SHALL reject the whole configuration change, keep every previous value of that Authority unchanged, and show an error message that names each failing value and its allowed range. The allowed ranges are: acknowledgement SLA 1 to 720 hours; repair SLA 1 to 8,760 hours (365 days); merge distance 1 m to 100 m; inspection sample rate 0% to 100%; Warranty_Period 1 to 60 months; each Risk_Score factor weight 0 to 100, with at least one weight above 0.
4. WHEN a Platform_Administrator saves a configuration change, THE Platform SHALL record in the Audit_Log the Platform_Administrator, the Authority, each changed value with its previous and new value, and the timestamp of the save.
5. WHILE an Incident or Work_Order created before a configuration change is open, THE Platform SHALL keep applying the SLA, merge distance, inspection sample rate and Warranty_Period values that were in force when that Incident or Work_Order was created.
6. IF an Authority has no configured value for the merge distance, inspection sample rate, Warranty_Period or the Critical, High or Medium repair SLA, THEN THE Platform SHALL apply the Platform defaults: merge distance 15 m, inspection sample rate 10%, Warranty_Period 12 months, and repair SLA 72 hours for Critical, 168 hours (7 days) for High and 720 hours (30 days) for Medium.
7. IF an Authority has no configured acknowledgement SLA or Low repair SLA, THEN THE Platform SHALL block the Routing_Engine from assigning Incidents to that Authority, place the Incidents in the War_Room triage queue, and show the Platform_Administrator which values are missing.

### Requirement 19: Availability, Scalability and Resilience

**User Story:** As a War_Room_Operator, I want the Platform to stay available through load shedding and rain-season peaks, so that reporting and the campaign view keep working when they are needed most.

Traceability: NFR-1, NFR-2, NFR-4

#### Acceptance Criteria

1. THE Reporting_Service SHALL achieve at least 99.5% availability in each calendar month. Availability is measured as the percentage of minutes in which the Reporting_Service accepts a Report and returns a reference number. Minutes of planned maintenance that falls entirely outside 06:00 to 20:00 SAST are excluded from the measurement.
2. THE Platform SHALL achieve at least 99% availability in each calendar month for the back-office modules: the Dedup_Service, Routing_Engine, Risk_Engine, Work_Order_Service, QA_Service, Finance_Module, Escalation_Service, Notification_Service, Campaign_Dashboard and Authority_Dashboard. Availability is measured as the percentage of minutes in which an authorised user can complete that module's primary function. Minutes of planned maintenance that falls entirely outside 06:00 to 20:00 SAST are excluded from the measurement.
3. WHILE the number of Reports received in a calendar day is 50,000 or fewer, THE Reporting_Service SHALL confirm receipt of each Report within 3 seconds over a 3G connection and create every received Report without loss.
4. WHILE the number of Reports received in a calendar day is more than 50,000 and no more than 250,000, THE Reporting_Service SHALL confirm receipt of each Report within 3 seconds over a 3G connection, create every received Report without loss, and pass each Report to the Dedup_Service within 60 minutes of receipt.
5. IF the number of Reports received in a calendar day exceeds 250,000, THEN THE Reporting_Service SHALL accept and confirm each additional Report with a reference number, retain every additional Report without loss, and pass each additional Report to the Dedup_Service within 24 hours of receipt.
6. THE Platform SHALL be hosted in data centres whose backup power keeps the Reporting_Service and the back-office modules running without interruption through a mains power outage, including load shedding, of at least 8 consecutive hours.
7. IF the Reporting_Service or a back-office module becomes unavailable outside planned maintenance, THEN THE Platform SHALL restore the affected service within 4 hours and retain every Report, Incident, Work_Order and Audit_Log entry that was confirmed before the outage.

### Requirement 20: Detection Signal Ingestion

**User Story:** As a War_Room_Operator, I want pothole signals from navigation apps, fleets and partner phone apps received automatically, so that potholes are found without anyone stopping to report them.

Traceability: BR-1.7 (narrowed to partner Signal feeds), BR-1.8, AP-1, AP-3, AP-4, AP-5, AP-6, P1, P3

#### Acceptance Criteria

1. WHEN an active Signal_Source submits a payload to the Ingestion_Gateway with a valid Partner_Credential, THE Ingestion_Gateway SHALL accept the payload, return an acknowledgement with a unique ingestion identifier within 2 seconds of receipt for at least 95% of payloads in each calendar day, and publish the payload to the Event_Bus.
2. WHILE the Waze for Cities Signal_Source is active, THE Waze_Connector SHALL retrieve pothole and road-hazard alerts from the Waze for Cities partner feed at intervals of no more than 5 minutes, and SHALL submit to the Ingestion_Gateway each alert whose Waze alert identifier has not been retrieved before.
3. THE Ingestion_Gateway SHALL accept fleet telematics shock events and phone vibration events from partner Signal_Sources in the format defined in the Platform Signal API specification, each containing a source event identifier, a GPS location, an observation timestamp and a shock magnitude. Payloads that lack any of these fields are rejected under Requirement 21.2.
4. IF a payload has a missing, expired, revoked or invalidly signed Partner_Credential, THEN THE Ingestion_Gateway SHALL reject the payload with an authentication error, create no Signal, publish nothing to the Event_Bus, and record the rejected attempt in the Audit_Log with the Signal_Source identifier claimed in the payload, or "unknown" if the payload claims none.
5. IF a Signal_Source exceeds its configured rate limit (default 100 payloads per second, allowed range 1 to 10,000 payloads per second, measured per Signal_Source), THEN THE Ingestion_Gateway SHALL reject each excess payload with a rate-limit error that states the retry interval in seconds, create no Signal for the rejected payload, and leave already accepted payloads unchanged.
6. IF a Signal_Source submits a payload with the same Signal_Source identifier and source event identifier as an already accepted payload, THEN THE Ingestion_Gateway SHALL create no second Signal, publish nothing further to the Event_Bus, and return the original ingestion identifier (idempotence).
7. WHEN the Signal_Parser has parsed an accepted payload under Requirement 21.1, THE Platform SHALL create a Signal recording the Signal_Source, the Signal_Source type, the GPS location, the observation timestamp and the ingestion timestamp (SAST, to the nearest second), and pass the Signal to the Fusion_Engine within 5 minutes of payload acceptance.
8. THE Platform SHALL create Incidents from Signals only through the Fusion_Engine under Requirement 24.
9. WHEN a phone vibration event or fleet telematics shock event is accepted, THE Ingestion_Gateway SHALL remove every device identifier, phone number, user account identifier, driver name and vehicle registration number before the payload is published to the Event_Bus or stored. In their place THE Ingestion_Gateway SHALL store a pseudonymous device identifier that stays the same for one source device within a period of at most 24 hours and changes at least every 24 hours.
10. WHILE the Event_Bus is unavailable, THE Ingestion_Gateway SHALL keep accepting and acknowledging payloads under criterion 1, retain every accepted payload for an Event_Bus outage of up to 24 hours, and publish the retained payloads to the Event_Bus in order of receipt, without loss, within 15 minutes after the Event_Bus becomes available.
11. IF the Waze_Connector fails 3 consecutive retrievals, or an active Signal_Source delivers no payload for 60 consecutive minutes during its configured active hours, THEN THE Platform SHALL mark the Signal_Source as "degraded", notify the Platform_Administrator within 15 minutes, record the status change in the Audit_Log, and continue processing Signals from every other Signal_Source.
12. WHEN a Signal_Source marked "degraded" delivers an accepted payload, or the Waze_Connector completes a successful retrieval, THE Platform SHALL remove the "degraded" mark, notify the Platform_Administrator within 15 minutes, and record the status change in the Audit_Log.
13. IF the Event_Bus has been unavailable for more than 24 hours and the Ingestion_Gateway can retain no further payloads, THEN THE Ingestion_Gateway SHALL reject each new payload with an error indicating temporary unavailability and a retry interval, create no ingestion identifier for the rejected payload, and keep every payload already accepted.
14. IF a Platform_Administrator enters a Signal_Source rate limit outside 1 to 10,000 payloads per second, THEN THE Platform SHALL reject the value with an error stating the allowed range and keep the previous rate limit.

### Requirement 21: Signal Parsing and Canonical Signal Format

**User Story:** As a Platform_Administrator, I want every partner payload converted into one standard Signal record, so that all detection sources can be fused, audited and exchanged in an open format.

Traceability: BR-1.7, BR-1.8, AP-2, AP-4

#### Acceptance Criteria

1. WHEN an accepted payload is in a supported format (Waze for Cities alert, partner telematics or vibration event as defined in the Platform Signal API specification, Edge_Kit detection message, or drone detection record), THE Signal_Parser SHALL parse the payload into a Signal record. The Signal record SHALL contain the ingestion identifier, the Signal_Source, the Signal_Source type, the source event identifier, the GPS location, the observation timestamp and the ingestion timestamp. Where the payload carries them, the record SHALL also contain the shock magnitude, the Detection confidence (0 to 100), the Detection_Model version, the area in square metres (0.01 to 1,000.00), the depth in millimetres (1 to 500) and references to Blurred_Imagery images.
2. IF a payload fails validation against the schema of its format, lacks a source event identifier, GPS location or observation timestamp, has a coordinate outside longitude -180 to 180 or latitude -90 to 90, has an observation timestamp more than 5 minutes after the ingestion timestamp, or carries a Detection confidence, area or depth outside the ranges in criterion 1, THEN THE Signal_Parser SHALL reject the payload and create no Signal. THE Signal_Parser SHALL record the rejection against the Signal_Source with the ingestion identifier and each failing field, and SHALL leave every existing Signal unchanged.
3. IF a fleet telematics shock event or phone vibration event lacks a shock magnitude, or an Edge_Kit detection message or drone detection record lacks a Detection confidence or Detection_Model version, THEN THE Signal_Parser SHALL reject the payload, create no Signal, and record the rejection against the Signal_Source with the ingestion identifier and each missing field.
4. IF an accepted payload is in none of the supported formats listed in criterion 1, THEN THE Signal_Parser SHALL reject the payload, create no Signal, and record the rejection against the Signal_Source with the ingestion identifier and the reason "unsupported format".
5. WHEN a Platform_Administrator views a Signal_Source, THE Platform SHALL display the count of payloads rejected by the Signal_Parser for that Signal_Source in the previous 24 hours and the previous 30 days, and for each of the most recent 100 rejections the ingestion identifier, the rejection timestamp and each failing field.
6. THE Signal_Printer SHALL format each Signal record as JSON conforming to the Platform canonical Signal schema. The output SHALL contain every field of the Signal record listed in criterion 1 that holds a value, with coordinates in WGS84 decimal degrees to at least 7 decimal places and timestamps to the second with the time zone offset stated.
7. FOR ALL valid Signal records, printing then parsing SHALL produce an equivalent Signal record (round-trip property). Two Signal records are equivalent when they have the same field values, coordinates equal to within 0.0000001 degrees and timestamps equal to the second.
8. WHEN a Platform_Administrator requests an export of Signals for a selected Signal_Source, Geographic_Unit and date range of observation timestamps of 1 to 366 days, THE Signal_Printer SHALL produce a file of canonical Signal JSON records containing every matching Signal, excluding the fields removed under Requirement 20.9, and SHALL display the count of exported Signals. IF no Signal matches, THEN THE Signal_Printer SHALL produce a file with zero records and display a count of 0.
9. IF a Signal export request has no Signal_Source, no Geographic_Unit, an end date earlier than the start date, or a date range longer than 366 days, THEN THE Platform SHALL reject the request, display an error identifying each failing field, and produce no file.

### Requirement 22: Vehicle-Mounted Camera Detection (Edge_Kit)

**User Story:** As a municipal Roads_Manager, I want cameras on buses and municipal vehicles to detect potholes as the vehicles drive their normal routes, so that I get a trusted pothole inventory without sending inspectors out.

Traceability: BR-1.8, BR-2.2, AP-5, AP-6, AP-8, P2

#### Acceptance Criteria

1. WHILE an Edge_Kit is powered on and the host vehicle GPS speed is above 5 km/h, THE Edge_Kit SHALL run the installed Detection_Model on the device and create, for each detected pothole, one detection message containing the GPS location, the capture timestamp, the Detection_Model version, the Detection confidence as an integer from 0 to 100, the estimated area in square metres (0.01 to 1,000.00) and one Blurred_Imagery image.
2. THE Edge_Kit SHALL blur every face and every vehicle registration plate in each image on the device before the image is stored for upload.
3. THE Edge_Kit SHALL upload only Blurred_Imagery images and detection messages, SHALL delete from the device each unblurred captured frame within 60 seconds of capture, and SHALL delete from the device each captured frame that contains no Detection within 60 seconds of capture.
4. WHEN a new Edge_Kit software or Detection_Model version is submitted for release, THE Platform SHALL require a recorded blurring test result for that version on the Platform blurring evaluation set, and SHALL block release of the version until a result is recorded showing that all faces and vehicle registration plates are blurred in at least 99% of frames; IF the recorded result is below 99%, THEN THE Platform SHALL keep the release blocked and display the recorded percentage.
5. WHILE the Edge_Kit has no network connection, THE Edge_Kit SHALL store detection messages and their Blurred_Imagery images on the device for at least 72 hours of driving, and SHALL upload the stored messages, oldest first, within 15 minutes after connectivity returns.
6. IF the Edge_Kit storage is full, THEN THE Edge_Kit SHALL delete the oldest stored detection message and its Blurred_Imagery image to store the newest one, and report the count of deleted messages with the next upload.
7. THE Edge_Kit SHALL authenticate every upload to the Ingestion_Gateway with a signed device certificate issued as the Edge_Kit's Partner_Credential, and uploads with a missing, expired, revoked or invalidly signed certificate SHALL be rejected under Requirement 20.4.
8. WHEN a Platform_Administrator publishes a Detection_Model version with Model_Registry status "approved" to Edge_Kits, THE Edge_Kit SHALL install the version within 24 hours of the Edge_Kit's next network connection and report the installed version to the Platform.
9. THE Platform SHALL record, for each Edge_Kit, the device identifier, the host vehicle registration, the host organisation, the installed software and Detection_Model versions and the date and time of last upload.
10. IF the Edge_Kit cannot complete blurring of every face and vehicle registration plate in an image, THEN THE Edge_Kit SHALL delete the image from the device, upload no image for that Detection, and include the count of discarded images with the next upload.
11. IF a Platform_Administrator attempts to publish to Edge_Kits a Detection_Model version whose Model_Registry status is not "approved", THEN THE Platform SHALL reject the publication, display a message that only approved versions can be published, and leave the installed version on every Edge_Kit unchanged.
12. IF installation of a published version fails on an Edge_Kit, THEN THE Edge_Kit SHALL continue running the previously installed version and report the installation failure and the version still installed to the Platform within 15 minutes of the failure, and THE Platform SHALL notify the Platform_Administrator within 15 minutes of receiving the report.

### Requirement 23: Drone Survey Operations

**User Story:** As a War_Room_Operator, I want certified drone operators sent to survey rural roads, storm-damaged areas and doubtful detections, so that we get measured pothole data where vehicle sensors are thin.

Traceability: BR-1.8, BR-2.2, AP-5, AP-6, P4, Design document drone operations concept

#### Acceptance Criteria

1. WHEN a scheduled survey date configured by a Roads_Manager for a set of 1 or more Road_Segments of the Roads_Manager's Authority is reached at 00:00:00 SAST, THE Platform SHALL, within 15 minutes, create a Flight_Request with trigger type "scheduled", the Road_Segments, the total length of those Road_Segments in km and the required completion date configured with the schedule (1 to 90 days after the scheduled survey date).
2. WHEN SAWS issues a heavy rainfall or flood warning covering a Geographic_Unit, THE Platform SHALL, within 2 hours of receiving the warning, create one Flight_Request with trigger type "post-storm" per Authority that has one or more Road_Segments on its configured post-storm survey list in that Geographic_Unit, containing those Road_Segments and a required completion date 48 hours after the warning is received.
3. WHEN a Candidate_Incident in a Rural Settlement_Area has a Confidence_Score at or above the review threshold and below the auto-verify threshold and remains unconfirmed and unrejected for the configured waiting period (default 7 days, allowed range 1 to 60 days), THE Platform SHALL create a Flight_Request with trigger type "low-confidence" for the nearest Road_Segment within 30 m of the Candidate_Incident, with a required completion date 14 days after creation, unless that Candidate_Incident already has a Flight_Request that is not completed.
4. WHEN the QA_Service selects a closed Incident for a drone repair audit at 6 months or 12 months after the start of the Warranty_Period, THE Platform SHALL create a Flight_Request with trigger type "repair audit" for the Road_Segment matched to the Incident under Requirement 6.2, with a required completion date 30 days after creation.
5. WHEN a Roads_Manager of the owning Authority or a War_Room_Operator approves a Flight_Request with a planned flight date on or before the required completion date, THE Platform SHALL, within 15 minutes, offer the Flight_Request to every Drone_Operator on the National_Drone_Panel whose SACAA drone registration, Remote Operator Certificate, remote pilot licence, Air Service Licence and RPA Letter of Approval are all valid on the planned flight date, and record the approval in the Audit_Log.
6. IF a Flight_Request is assigned to a Drone_Operator that lacks, on the planned flight date, a valid SACAA drone registration, Remote Operator Certificate, licensed remote pilot, Air Service Licence or RPA Letter of Approval, THEN THE Platform SHALL reject the assignment, display each missing or expired document, and leave the Flight_Request unassigned.
7. IF a Drone_Operator submits a flight plan designated BVLOS, THEN THE Platform SHALL reject the flight plan with a message stating that only VLOS operations are in the pilot scope, and leave the Flight_Request unchanged.
8. WHEN a Drone_Operator uploads imagery for a Flight_Request, THE Platform SHALL blur every face and vehicle registration plate within 24 hours of upload, and SHALL make the imagery available before blurring only to the uploading Drone_Operator, the Information_Officer and users holding a Raw_Imagery access approval under Requirement 28.3.
9. WHEN the Blurred_Imagery of a Flight_Request is available, THE Platform SHALL, within 48 hours of upload, process the imagery with the Detection_Model version that has status "approved" in the Model_Registry, produce for each detected pothole a Detection with GPS location, area in square metres (0.01 to 1,000.00), depth in millimetres (1 to 500), Detection confidence (0 to 100) and Detection_Model version, and pass each Detection to the Fusion_Engine as a Signal.
10. WHEN Detections have been produced for all uploaded imagery of a Flight_Request, THE Platform SHALL set the Flight_Request status to "completed", record the Drone_Operator, the flight date, the km surveyed and the Flight_Request cost in Rand (0.00 to 9,999,999.99), add the cost to the Detection_Cost of the drone Signal_Source type for the owning Authority and the month of the flight date, and record the completion in the Audit_Log.
11. IF imagery for an approved Flight_Request has not been uploaded by 23:59:59 SAST on the required completion date (or, for "post-storm" Flight_Requests, by the required completion time), THEN THE Platform SHALL mark the Flight_Request as "overdue" and notify the approving user and the War_Room within 15 minutes.
12. IF no Drone_Operator on the National_Drone_Panel holds valid SACAA documents for the planned flight date of an approved Flight_Request, or no Drone_Operator accepts the offer within 48 hours of the offer, THEN THE Platform SHALL leave the Flight_Request unassigned, mark it as "no operator available", and notify the approving user and the War_Room within 15 minutes.
13. IF a Drone_Operator uploads imagery for a Flight_Request that is not assigned to that Drone_Operator, or uploads an image without an embedded GPS location and capture timestamp, THEN THE Platform SHALL reject each failing image, display the reason for each rejected image to the Drone_Operator, keep the accepted images, and leave the Flight_Request status unchanged.
14. IF a Flight_Request completion is submitted without a flight date, without km surveyed, or with a cost missing or outside R0.00 to R9,999,999.99, THEN THE Platform SHALL reject the completion, display each failing field, leave the Flight_Request status unchanged and add no amount to the Detection_Cost.

### Requirement 24: Fusion and Confidence Engine

**User Story:** As a Triage_Officer, I want signals from all sources merged per location and scored for confidence, so that I confirm real potholes quickly and crews are not sent to false alarms.

Traceability: BR-2.2, AP-1, AP-3, AP-8, P5

#### Acceptance Criteria

1. WHEN the Fusion_Engine receives a Signal, THE Fusion_Engine SHALL, within 15 minutes of receipt, link the Signal as follows. First, it links the Signal to the nearest open Incident within the merge distance. If no open Incident is within the merge distance, it links the Signal to the nearest Candidate_Incident within the merge distance that has not been confirmed, rejected, expired or converted into an Incident. If neither exists, it creates a new Candidate_Incident at the Signal location. The merge distance is the one configured for the owning Authority of the nearest Road_Segment within 30 m of the Signal location, or the Platform default of 15 m (Requirement 18.6) if no Road_Segment lies within 30 m. The location of a Candidate_Incident is the GPS location of its first linked Signal. If two candidates are at equal distance, the Fusion_Engine links the Signal to the one created earliest.
2. FOR ALL Signals accepted by the Platform, THE Fusion_Engine SHALL keep each Signal linked to exactly one Candidate_Incident or one Incident (invariant).
3. FOR ALL sets of Signals, THE Fusion_Engine SHALL produce the same Candidate_Incidents, with the same linked Signals, when the same merge distance is applied again to the already-fused result (idempotence).
4. WHEN a Signal is linked to a Candidate_Incident or Incident, THE Fusion_Engine SHALL, within the 15 minutes of criterion 1, recalculate an integer Confidence_Score from 0 to 100. The calculation SHALL use the number of linked Signals, the number of distinct Signal_Source types, the Detection confidence of each linked Signal, the age of each linked Signal and the recorded precision of each Signal_Source type. The Fusion_Engine SHALL also calculate a suggested Severity of Low, Medium, High or Critical from the measured area, the measured depth and the shock magnitude of the linked Signals, using each of these values where at least one linked Signal provides it. IF no linked Signal provides a measured area, measured depth or shock magnitude, THEN THE Fusion_Engine SHALL record the suggested Severity as "not available".
5. FOR ALL Candidate_Incidents, THE Fusion_Engine SHALL produce a Confidence_Score after linking a Signal from a Signal_Source type not already linked that is greater than or equal to the Confidence_Score before linking, where both scores are calculated at the same point in time (monotonicity).
6. WHEN the Confidence_Score of a Candidate_Incident reaches the review threshold (default 50, allowed range 1 to 99), THE Fusion_Engine SHALL, within 15 minutes, place the Candidate_Incident in the remote verification queue of the owning Authority of the nearest Road_Segment within 30 m. If no Road_Segment lies within 30 m, THE Fusion_Engine SHALL place the Candidate_Incident in the War_Room triage queue marked as "no road match".
7. THE Platform SHALL display, for each Candidate_Incident in the remote verification queue, the Confidence_Score, the suggested Severity (or "not available"), the count of linked Signals per Signal_Source type, the Detection_Model version of each Detection, the Blurred_Imagery images, and the measured area in square metres and measured depth in millimetres where a linked Signal provides them.
8. WHEN a Triage_Officer confirms a Candidate_Incident with a Severity of Low, Medium, High or Critical, THE Platform SHALL create an Incident with status "verified" and that Severity, link all Signals of the Candidate_Incident to the Incident, remove the Candidate_Incident from the remote verification queue, record the confirmation in the Audit_Log, and route the Incident under Requirement 6.
9. WHEN a Triage_Officer rejects a Candidate_Incident with a reason of "not a pothole", "duplicate", "private property" or "other road defect", THE Platform SHALL set the Candidate_Incident to "rejected", remove it from the remote verification queue, retain all linked Signals, and record the decision and reason in the Audit_Log for use under Requirement 25.
10. WHERE an Authority has enabled auto-verification, WHEN the Confidence_Score of a Candidate_Incident in that Authority's remote verification queue reaches the auto-verify threshold (default 90, allowed range from the review threshold plus 1 to 100) and the suggested Severity is not "not available", THE Fusion_Engine SHALL, within 15 minutes, create an Incident with status "verified" and the suggested Severity, link all Signals of the Candidate_Incident to the Incident, mark the Incident as "auto-verified, awaiting confirmation", keep the Incident in the remote verification queue for Triage_Officer confirmation, record the auto-verification in the Audit_Log, and route the Incident under Requirement 6.
11. IF a Roads_Manager includes in a Work_Order an Incident marked "auto-verified, awaiting confirmation", THEN THE Work_Order_Service SHALL reject the Work_Order creation, create no Work_Order, and display a message that a Triage_Officer must confirm the Incident before dispatch.
12. WHEN a Triage_Officer confirms an Incident marked "auto-verified, awaiting confirmation" with a Severity of Low, Medium, High or Critical, THE Platform SHALL remove the mark, store the Severity chosen by the Triage_Officer, remove the Incident from the remote verification queue, and record the confirmation and any Severity change, with previous and new Severity, in the Audit_Log.
13. WHEN a Report is received within the merge distance of a Candidate_Incident and of no open Incident, THE Dedup_Service SHALL create the new Incident required by Requirement 5.2 from that Candidate_Incident, with status "received". THE Dedup_Service SHALL link the Report and all Signals of the Candidate_Incident to the new Incident, set the Candidate_Incident to "converted", and remove the Candidate_Incident from the remote verification queue.
14. IF a Candidate_Incident below the review threshold receives no new Signal for the configured expiry period (default 30 days, allowed range 1 to 365 days), THEN THE Fusion_Engine SHALL set the Candidate_Incident to "expired" and retain the Candidate_Incident and its Signals for model monitoring.
15. IF a Platform_Administrator enters a review threshold, auto-verify threshold, waiting period or expiry period outside its allowed range, THEN THE Platform SHALL reject the value with an error naming the field and its allowed range, and keep the previous value.
16. WHEN a Platform_Administrator saves a change to a review threshold, auto-verify threshold, auto-verification setting, waiting period or expiry period, THE Platform SHALL record the previous and new values in the Audit_Log.
17. IF a Triage_Officer submits a confirmation without a Severity or with a value other than Low, Medium, High or Critical, or submits a rejection without a reason or with a reason other than "not a pothole", "duplicate", "private property" or "other road defect", THEN THE Platform SHALL refuse the decision, display an error indicating the missing or invalid value, and leave the Candidate_Incident or Incident and its queue placement unchanged.
18. IF a Triage_Officer submits a confirmation or rejection for a Candidate_Incident that has already been confirmed, rejected, expired or converted into an Incident, THEN THE Platform SHALL refuse the decision, display a message stating the current state of the Candidate_Incident, and create no Incident.

### Requirement 25: Detection Model Lifecycle (MLOps)

**User Story:** As a Model_Reviewer, I want every detection model versioned, measured against officer decisions and monitored for drift, so that automated detection stays accurate, fair and explainable.

Traceability: BR-2.2, AP-8, P2, P5, Design document governance (AI ethics and model review)

#### Acceptance Criteria

1. THE Platform SHALL hold a Model_Registry entry for each Detection_Model version. Each entry SHALL contain the version identifier, the training data reference, the evaluation precision and recall, the separate Urban and Rural Settlement_Area evaluation results, the approving Model_Reviewer and approval date, the release date and the status (candidate, approved or retired). THE Platform SHALL give every newly registered version the status "candidate".
2. THE Platform SHALL record on every Detection the Detection_Model version that produced the Detection. The recorded version SHALL stay unchanged after that version is retired or rolled back.
3. IF a Model_Reviewer attempts to approve a Detection_Model version that has any of the failing conditions below, THEN THE Platform SHALL reject the approval, keep the version status "candidate", and display each failing condition:
   - evaluation precision below 90%
   - evaluation recall below 80%
   - Urban or Rural Settlement_Area evaluation results missing
   - for a version that runs on Edge_Kits, no recorded blurring test result meeting Requirement 22.4
4. WHEN a Triage_Officer confirms or rejects a Candidate_Incident, or confirms or rejects an Incident that has linked Detections, THE Platform SHALL record against each linked Detection and its Detection_Model version the decision (confirmed or rejected), the Triage_Officer and the decision timestamp.
5. WHEN a user requests the model performance report, THE Platform SHALL report precision and recall per Detection_Model version, per Signal_Source type and per Settlement_Area type (Urban, Rural), for the 30 days ending at the time of the request:
   - Precision is the number of reviewed Detections confirmed by Triage_Officers divided by the number of reviewed Detections. A reviewed Detection is one with a decision recorded under criterion 4 in the period.
   - Recall is the number of potholes on Ground_Truth_Surveys completed in the period that are matched by a Detection, divided by the number of potholes recorded on those surveys. A Detection matches a pothole when it lies within the owning Authority's configured merge distance of the pothole and was captured within 7 days of the survey date.
   - Each value is a percentage to one decimal place.
   - IF a divisor is zero, THEN THE Platform SHALL display "no data" for that value.
6. IF the 30-day precision of an approved Detection_Model version falls below 90%, or more than 5 percentage points below the version's evaluation precision, THEN THE Platform SHALL raise a drift alert to the Platform_Administrator and the Model_Reviewers within 24 hours. The following rules apply:
   - Precision is calculated as in criterion 5, at least once every 24 hours, over at least 100 reviewed Detections.
   - The alert SHALL state the version identifier, the 30-day precision, the evaluation precision and the count of reviewed Detections.
   - THE Platform SHALL raise no further drift alert for the same version until its 30-day precision has returned to or above both limits.
7. IF the 30-day officer-confirmed precision of auto-verified Incidents for an Authority falls below 90%, THEN THE Platform SHALL, within 24 hours, disable auto-verification for that Authority, notify the Authority Roads_Manager and the Platform_Administrator, and record the change in the Audit_Log. The following rules apply:
   - An auto-verified Incident is an Incident marked "auto-verified, awaiting confirmation".
   - Officer-confirmed precision is the number of such Incidents confirmed under Requirement 24.12, divided by the number confirmed or rejected by a Triage_Officer in the 30 days before the calculation.
   - Precision is calculated at least once every 24 hours, over at least 50 reviewed Incidents.
   - Incidents already marked "auto-verified, awaiting confirmation" SHALL keep that mark.
   - Auto-verification SHALL stay disabled until a Platform_Administrator re-enables it.
8. WHEN a Platform_Administrator rolls back the currently deployed approved Detection_Model version, THE Platform SHALL:
   - redeploy the most recent earlier version with status "approved" to drone image processing within 24 hours of the rollback;
   - publish that earlier version to Edge_Kits for installation under Requirement 22.8, within 24 hours of each Edge_Kit's next network connection;
   - set the rolled-back version status to "retired";
   - record the rollback, with both version identifiers, in the Audit_Log.
9. WHEN a Model_Reviewer approves a candidate Detection_Model version that has none of the failing conditions in criterion 3, THE Platform SHALL set the version status to "approved" and record the approving Model_Reviewer and approval date in the Model_Registry and the Audit_Log.
10. IF a Platform_Administrator attempts to publish to Edge_Kits or deploy to drone image processing a Detection_Model version whose status is not "approved", THEN THE Platform SHALL reject the action, leave the deployed version unchanged, and display a message that only approved versions can be deployed.
11. IF a Platform_Administrator requests a rollback when no earlier Detection_Model version with status "approved" exists for the same detection type (Edge_Kit or drone), THEN THE Platform SHALL reject the rollback, leave the deployed version and its status unchanged, and display a message that no approved earlier version is available.

### Requirement 26: Two-Way Map Integration with Waze for Cities

**User Story:** As a motorist, I want Waze and Google Maps to warn me about known potholes and repair closures, so that I can avoid damage until the pothole is fixed.

Traceability: AP-7, P6, BO-8, Design document concept "Waze for Cities feed" (two-way)

#### Acceptance Criteria

1. WHEN an Incident reaches status "verified" (including an Incident marked "auto-verified, awaiting confirmation"), or an Incident is reopened with status "assigned" after a failed inspection under Requirement 11.4, THE Waze_Connector SHALL, within 15 minutes, publish one pothole hazard to Waze for Cities containing the Incident GPS location, the hazard type "pothole", the Severity and the Incident reference number, and SHALL keep at most one published hazard per Incident at any time.
2. WHEN an Incident status changes to "repaired" or "rejected", THE Waze_Connector SHALL remove the published hazard of that Incident from Waze for Cities within 15 minutes of the status change.
3. WHEN a Work_Order records a planned lane or road closure (Requirement 10.11) with a Road_Segment, a start time and an end time, THE Waze_Connector SHALL publish the closure to Waze for Cities within 15 minutes of the closure being recorded, and SHALL remove the closure within 15 minutes after the end time or the Work_Order closure, whichever is earlier.
4. THE Waze_Connector SHALL format each published hazard and closure according to the Waze for Cities CIFS specification.
5. FOR ALL hazard and closure records, formatting as CIFS then parsing the CIFS output SHALL produce an equivalent record (round-trip property). Two records are equivalent when they have the same field values, coordinates equal to within 0.0000001 degrees and timestamps equal to the second.
6. THE Waze_Connector SHALL exclude from every published hazard and closure all reporter data, photos, Signal_Source identifiers and Contractor names.
7. IF publication, update or removal of a hazard or closure fails, THEN THE Waze_Connector SHALL retry at least every 5 minutes until the operation succeeds or 2 hours have passed since the first failure; IF the operation still fails after 2 hours, THEN THE Waze_Connector SHALL notify the Platform_Administrator within 15 minutes, identifying the Incident reference number or Work_Order and the failed operation, and SHALL leave the Incident and Work_Order unchanged.
8. THE Platform SHALL record, for each Incident, the date and time the hazard was first published to Waze for Cities and the date and time the hazard was removed, and, for each Work_Order closure, the date and time the closure was published and removed.
9. WHEN the Severity of an Incident with a published hazard changes, including a Severity change made when a Triage_Officer confirms an Incident marked "auto-verified, awaiting confirmation" under Requirement 24.12, THE Waze_Connector SHALL update the published hazard with the new Severity within 15 minutes of the change.
10. IF a Work_Order closure is recorded with an end time that is not later than the start time, or with no Road_Segment, start time or end time, THEN THE Work_Order_Service SHALL reject the closure, display an error message identifying each failing field, publish nothing to Waze for Cities, and leave the Work_Order unchanged.

### Requirement 27: Detection Coverage Metrics on the Campaign_Dashboard

**User Story:** As a War_Room_Operator, I want to see how many potholes are found without a manual report, how fast and at what cost per source, by area, so that I can judge whether remote detection works and spot areas that are under-detected.

Traceability: BR-9.1, BO-3, Design document "Measuring the design", Design document risk "Detection bias toward wealthy, well-connected areas"

#### Acceptance Criteria

1. THE Campaign_Dashboard SHALL display, for each displayed Geographic_Unit, the count of remotely detected Incidents and the share of verified Campaign Incidents that are remotely detected, as a percentage to one decimal place. A verified Campaign Incident is a Campaign Incident that has reached status verified at any time, including Incidents now in status assigned, scheduled, repaired or closed. IF the number of verified Campaign Incidents is zero, THEN THE Campaign_Dashboard SHALL display "no data" in place of the share.
2. THE Campaign_Dashboard SHALL display, for each displayed Geographic_Unit, the median time in hours, to one decimal place, from the observation timestamp of the first linked Signal to the time of verification, for verified Campaign Incidents that have at least one linked Signal. IF no verified Campaign Incident in the Geographic_Unit has a linked Signal, THEN THE Campaign_Dashboard SHALL display "no data" in place of the median.
3. THE Campaign_Dashboard SHALL display, for each displayed Geographic_Unit, the count of verified Campaign Incidents for each Signal_Source type of the earliest linked Signal, and a count of verified Campaign Incidents whose first linked item was a Report. These counts SHALL sum to the number of verified Campaign Incidents of the Geographic_Unit.
4. THE Campaign_Dashboard SHALL display, for each displayed Geographic_Unit and Signal_Source type, the cost per verified Incident in Rand to 2 decimal places. The cost per verified Incident SHALL be the attributed Detection_Cost divided by the number of verified Campaign Incidents first detected by that Signal_Source type under criterion 3. The attributed Detection_Cost SHALL be the Detection_Costs recorded for that Signal_Source type for each calendar month that overlaps the Campaign period, apportioned to Geographic_Units in proportion to each Authority's count of verified Campaign Incidents first detected by that Signal_Source type in each Geographic_Unit. IF that number of Incidents is zero, THEN THE Campaign_Dashboard SHALL display "no data".
5. THE Campaign_Dashboard SHALL display, for each displayed Geographic_Unit, the count of Campaign Incidents created by a Triage_Officer confirmation from the remote verification queue (Requirement 24.8) for which no Field_App record (arrival time or photo) linked to the Incident or its Candidate_Incident exists with a timestamp earlier than the confirmation.
6. WHEN a Platform_Administrator, or a Roads_Manager for the Roads_Manager's own Authority, records a Detection_Cost for a Signal_Source type other than drone, an Authority and a calendar month no later than the current month, in Rand from 0.00 to 999,999,999.99, THE Finance_Module SHALL store the Detection_Cost and record the entry in the Audit_Log. If a Detection_Cost already exists for the same Signal_Source type, Authority and month, THE Finance_Module SHALL replace it and record both the previous value and the new value. Drone Detection_Costs are recorded automatically under Requirement 23.10.
7. FOR ALL Geographic_Units with child Geographic_Units, THE Campaign_Dashboard SHALL display Detection_Coverage_Metrics counts and Rand amounts for the parent that equal the sum across the child Geographic_Units, under the same roll-up rules as Requirement 3.9 (roll-up invariant). THE Campaign_Dashboard SHALL calculate shares, medians and per-Incident costs for the parent from the parent's underlying Incidents and Rand amounts, and SHALL NOT sum or average the child values.
8. WHEN a user selects a Metro or Local Municipality, THE Campaign_Dashboard SHALL display remotely detected verified Campaign Incidents per 100 km of paved road, to one decimal place, separately for the Urban and Rural Settlement_Areas. IF the paved road length of a Settlement_Area is zero or unknown, THEN THE Campaign_Dashboard SHALL display "no data" for that Settlement_Area.
9. IF, for a Campaign with status "active", the Rural value under criterion 8 of a Metro or Local Municipality is below the configured fraction (default 50%, allowed range 1% to 100%) of its Urban value, calculated from the Campaign start date to the current date and only where the Urban value is above zero, THEN THE Campaign_Dashboard SHALL flag the Municipality as "possible detection gap" within 24 hours of the condition first becoming true. THE Platform SHALL also, within the same 24 hours, send each Authority that owns at least one Rural paved Road_Segment of that Municipality one proposed "scheduled" Flight_Request per Campaign. The proposed Flight_Request SHALL cover that Authority's Rural paved Road_Segments of the Municipality and await approval under Requirement 23.5.
10. WHEN a user applies a filter for one or more Signal_Source types, THE Campaign_Dashboard SHALL recalculate the Detection_Coverage_Metrics using only Campaign Incidents with at least one linked Signal of any selected type, in combination with every other filter applied under Requirement 3.12, and SHALL display the applied Signal_Source type filter.
11. WHEN a user requests the CSV export of Requirement 3.16, THE Campaign_Dashboard SHALL include the Detection_Coverage_Metrics of each displayed Geographic_Unit in the export, including any "no data" values and the applied Signal_Source type filter.
12. IF a Detection_Cost entry is outside R0.00 to R999,999,999.99, lacks a Signal_Source type, Authority or month, names a month after the current month, names the drone Signal_Source type, or is submitted by a Roads_Manager for an Authority other than the Roads_Manager's own, THEN THE Finance_Module SHALL reject the entry with an error message identifying each failing field, keep any previously stored Detection_Cost unchanged, and record the rejected attempt in the Audit_Log.
13. IF a Platform_Administrator enters a detection gap fraction outside 1% to 100%, THEN THE Platform SHALL reject the value with an error message stating the allowed range, keep the previous value, and record the rejected attempt in the Audit_Log.
14. WHEN the condition in criterion 9 is no longer true for a flagged Municipality, THE Campaign_Dashboard SHALL remove the "possible detection gap" flag within 24 hours and leave any proposed or approved Flight_Request unchanged.

### Requirement 28: Imagery Privacy, Retention and Sensor Approval

**User Story:** As an Information_Officer, I want imagery blurred, raw imagery deleted on schedule and every new sensor type assessed before use, so that remote detection complies with POPIA.

Traceability: NFR-7, NFR-8, AP-2, AP-5, Design document "Security, privacy, governance and risks"

#### Acceptance Criteria

1. THE Platform SHALL provide the additional roles Drone_Operator, Information_Officer and Model_Reviewer, alongside the roles in Requirement 17.1, with these permission sets: Drone_Operator views only the Flight_Requests offered or assigned to the Drone_Operator, submits flight plans and uploads imagery for those Flight_Requests; Information_Officer approves DPIAs, grants and revokes access approvals for Raw_Imagery and views the Raw_Imagery access log; Model_Reviewer approves or rejects Detection_Model versions and views model performance reports.
2. THE Platform SHALL delete each Raw_Imagery file, including every backup and replica of the file, no later than the end of the configured retention period (default 30 days, allowed range 1 to 90 days) measured from the upload timestamp of the file. For each deletion, THE Platform SHALL record the file identifier and the deletion timestamp in the Audit_Log.
3. WHILE a Raw_Imagery file is retained, THE Platform SHALL grant access to the file only to the Information_Officer, to the Drone_Operator that uploaded the file, and to users holding an access approval recorded by the Information_Officer that names the user and the file or its Flight_Request. THE Platform SHALL record each access in the Audit_Log with the user, the file identifier and the timestamp.
4. THE Platform SHALL display only Blurred_Imagery to every user who is not granted access to the Raw_Imagery file under criterion 3. Until the Blurred_Imagery of an uploaded image has been produced, THE Platform SHALL display no image to those users.
5. IF a Platform_Administrator attempts to activate a Signal_Source type or sensor type that has no DPIA approved by the Information_Officer, THEN THE Platform SHALL reject the activation, keep the Signal_Source type or sensor type inactive, display a message that DPIA approval is required, and record the rejected attempt in the Audit_Log.
6. WHEN a Platform_Administrator activates a partner Signal_Source with a DPIA reference, a DPIA approval date, a Data_Sharing_Agreement reference and a Data_Sharing_Agreement expiry date later than the activation date, THE Platform SHALL activate the Signal_Source, store the four values against it, and record the activation in the Audit_Log.
7. IF the Data_Sharing_Agreement expiry date of an active partner Signal_Source passes at 23:59:59 SAST, THEN THE Platform SHALL suspend the Signal_Source within 15 minutes and from then on reject the Signal_Source's payloads at the Ingestion_Gateway. Signals accepted before the suspension SHALL remain unchanged. THE Platform SHALL notify the Platform_Administrator and the Information_Officer within 24 hours of the expiry.
8. THE Platform SHALL store Raw_Imagery, Blurred_Imagery and Signals, including all backups and replicas, only in data centres located in South Africa.
9. THE Platform SHALL exclude Raw_Imagery, Signal_Source device identifiers and pseudonymous device identifiers from every Public_Map output and every Waze_Connector output.
10. IF a Platform_Administrator enters a Raw_Imagery retention period outside 1 to 90 days, THEN THE Platform SHALL reject the value with an error stating the allowed range and keep the previous value.
11. IF a user who is not granted access under criterion 3 requests a Raw_Imagery file, THEN THE Platform SHALL deny the request, return no content of the file, display an error indicating insufficient permission, and record the denied attempt in the Audit_Log.
12. IF a Platform_Administrator attempts to activate a partner Signal_Source without a DPIA reference, a DPIA approval date, a Data_Sharing_Agreement reference or a Data_Sharing_Agreement expiry date, or with a Data_Sharing_Agreement expiry date on or before the activation date, THEN THE Platform SHALL reject the activation, keep the Signal_Source inactive, and display each missing or invalid value.

## Later-Phase Scope (not part of pilot acceptance)

These BRS items and design document concepts are recorded for traceability and will be specified in later releases. BR-1.7, BR-1.8 and BR-2.2 have moved into the pilot scope (Requirements 20 to 28) in the narrowed form noted below.

| BRS ID / source | Item | Priority / verdict | Planned phase |
|---|---|---|---|
| BR-1.4 | Zero-rated reporting on major mobile networks | S | National rollout |
| BR-1.5 | isiZulu, isiXhosa, Afrikaans and Sesotho language support | S | National rollout |
| BR-1.7 (remainder) | General bulk reporting API for fleets and insurers that submits Reports (the pilot covers partner Signal feeds only) | S | National rollout |
| BR-4.3 | Repair cost estimation per square metre | S | National rollout |
| BR-4.4 | Repeat-pothole trend analysis and resurfacing recommendations | S | National rollout |
| BR-4.5 | Predictive hotspot forecasting | C | Scale and extend |
| BR-5.5 | Fair rotation and preferential procurement in contractor allocation | S | National rollout |
| BR-5.6 | Bulk dispatch to sponsored repair partners | S | National rollout |
| BR-6.3 | Reporter repair confirmation and dispute-triggered re-inspection | S | National rollout |
| BR-6.4 | Contractor scorecards feeding allocation | S | National rollout |
| BR-7.2, BR-7.3 | Private co-funding and ring-fenced escrow | S | National rollout |
| BR-7.4 | Sponsor impact reports and recognition | C | Scale and extend |
| BR-7.5 | Invoice generation and export to authority financial systems | S | National rollout |
| BR-8.3 | Motorist damage-claim evidence pack | S | National rollout |
| BR-8.4 | Publication of planned works and road closures beyond the Waze for Cities closures in Requirement 26 | C | Scale and extend |
| BR-9.3 | Standard monthly and quarterly reports for Parliament, Treasury, MECs and councils | S | National rollout |
| — | Vala Zonke and metro system integration | — | National rollout (per BRS phasing) |
| Design doc | Satellite and aerial imagery change detection for network condition | Trial | Scale and extend |
| Design doc | Autonomous and connected vehicle defect data | Watch | Scale and extend (new Signal_Source types are accepted through Requirement 21) |
| Design doc | Google Street View analysis for baseline surface condition | Trial, licensing to confirm | National rollout |
| Design doc | BVLOS drone corridors and docked (drone-in-a-box) operations | Adopt when SACAA approvals allow | Scale and extend |
| Design doc | Provincial drone units (province-owned fleet and pilots) | Option | National rollout |

## Out of Scope (Release 1, per BRS)

- Full road rehabilitation, resurfacing and reconstruction project management
- Other road defects (traffic lights, signage, stormwater, road markings), including detection of such defects from vehicle or drone imagery
- Adjudication and payment of motorist damage claims
- Replacing authorities' ERP, procurement or financial systems
- Gravel road blading and maintenance
- Repair materials and methods design, and procurement design for detection services (per the design document scope)

## Assumptions and Open Questions

### Reference data and campaign

1. **Urban vs rural classification**: Settlement_Area is assumed to come from an official dataset (for example Stats SA settlement type or municipal urban edge boundaries). The source needs confirmation.
2. **District vs local roll-up**: Incidents are assigned to a Metro or Local Municipality. District Municipality totals roll up from their Local Municipalities, and Province totals sum Metro and Local Municipalities only (Requirement 3.9). Roads owned by a District Municipality are counted under the Authority, not as a separate geographic node.
3. **Campaign concept**: The BRS describes Vala Zonke coordination but does not define a "Campaign" entity. Requirement 2 introduces Campaigns with targets per Geographic_Unit to meet the stated objective; the sponsor should confirm.
4. **Backlog density metric**: Requirements 3.11 and 27.8 assume paved road length per Geographic_Unit is available from the Road_Ownership_Map.
5. **Pilot footprint**: The BRS pilot covers 1 metro, 1 province and 2 local municipalities. The design document proposes 1 metro, 1 district with a rural local municipality and 1 SANRAL freight corridor, so that every detection layer is tested. The sponsor needs to confirm one combined pilot area. The hierarchy and dashboards are designed for national coverage, but pilot data will be populated only for the pilot Authorities.
6. **Vala Zonke integration timing**: BRS phasing places Vala Zonke integration in national rollout. If historical Vala Zonke incidents are needed in the pilot Campaign view, a one-off import should be added to the pilot scope.

### SLAs, time and finance

7. **Mandatory SLA values**: The BRS gives no default acknowledgement SLA or Low severity repair SLA. Requirement 18.7 blocks routing to an Authority until both are set, so each pilot Authority must set them during onboarding. The sponsor may still choose national defaults.
8. **Calendar hours vs working days**: SLAs (Requirements 8 and 18) are measured in elapsed calendar hours. Ownership dispute escalation (Requirement 6.10) and inspection overdue checks (Requirement 11.6) use working days. The sponsor should confirm this mix is intended.
9. **Financial years**: Requirement 12.4 assumes 1 April to 31 March for SANRAL and provinces and 1 July to 30 June for municipalities. Metro road agencies are assumed to follow their municipality.
10. **Repair cost range**: Repair cost per Incident is aligned to R0.00 to R9,999,999.99 in Requirements 10.7, 10.9 and 12.4.

### Public outputs and privacy

11. **Photo privacy confirmation**: Requirement 14.5 needs a Triage_Officer step that confirms each photo contains no identifiable persons or vehicle registration plates. Requirement 5 does not yet include that step. The sponsor should confirm whether automatic blurring (Requirements 22 and 23) can replace or support manual confirmation, for Report photos and for Blurred_Imagery.
12. **Public_Map window**: Requirement 14 shows repaired Incidents and performance metrics for a rolling 12 months. The sponsor should confirm this window.
13. **Raw imagery retention**: The design document asks for deletion of raw imagery "within a set period". Requirement 28.2 assumes a default of 30 days, configurable from 1 to 90 days, pending Information_Officer advice.

### Remote detection (from the design document)

14. **Waze for Cities status**: Is Waze for Cities already active with SANRAL or any metro, and can the War_Room receive one national feed?
15. **Google Maps and Street View licensing**: Which licensing terms apply to automated analysis of Street View imagery? Street View baseline surveys stay in later phases until this is confirmed.
16. **Data-sharing partners**: Which insurers, e-hailing and fleet operators will share anonymised vibration and shock data, and on what terms? Requirement 20 assumes partners submit through the Platform Signal API.
17. **Minibus taxi hosting**: Can minibus taxi associations host Edge_Kits in exchange for incentives? The pilot assumes municipal vehicles and buses (P2).
18. **SACAA BVLOS position**: What is the current SACAA position on BVLOS road-corridor surveys and pending Part 101 amendments? The pilot is VLOS only (Requirement 23.7). Legal counsel should confirm the operator document list in Requirement 23.6.
19. **Hosting**: Who hosts the Platform: SITA, a SANRAL environment, or a certified public cloud region in South Africa? Requirements 17.6, 19.6 and 28.8 apply whichever option is chosen.
20. **Other defects from imagery**: Should vehicle and drone imagery also detect cracking, signage and stormwater defects from day one? The BRS excludes other defects, so this document keeps them out of scope.
21. **Confidence model and thresholds**: The Confidence_Score factors (Requirement 24.4) and the default review threshold (50) and auto-verify threshold (90) are initial values to be calibrated with P5 prototype results.
22. **Recall measurement**: Recall (Requirement 25.5) needs Ground_Truth_Surveys of sample routes. The pilot budget must cover these surveys; P2 and P4 manual surveys can serve as the first ones.
23. **Detection cost attribution**: Requirement 27.4 needs Detection_Costs per Signal_Source type. Edge_Kit, partner feed and analysis costs are assumed to be entered monthly by a Platform_Administrator or Roads_Manager; drone costs are recorded automatically per Flight_Request.
24. **SAWS warning feed**: Requirement 23.2 assumes the Platform can receive SAWS heavy rainfall and flood warnings electronically, mapped to Geographic_Units. The feed and its terms need confirmation.

### Remote detection defaults (refined Requirements 20 to 28)

25. **Pseudonym rotation**: Requirement 20.9 assumes a pseudonymous device identifier that rotates at least every 24 hours. This lets the Fusion_Engine relate repeat Signals from one device within a day but not across days. The Information_Officer should confirm that 24 hours meets the DPIA, and the data science team should confirm that it is long enough for source-precision estimates.
26. **Flight_Request time windows**: Requirement 23 assumes these defaults, pending confirmation with the National_Drone_Panel and pilot Authorities:
    - "low-confidence" Flight_Requests must be completed within 14 days of creation (Requirement 23.3);
    - "repair audit" Flight_Requests must be completed within 30 days of creation (Requirement 23.4);
    - "scheduled" Flight_Requests carry a completion window of 1 to 90 days after the scheduled survey date (Requirement 23.1);
    - a Drone_Operator has 48 hours to accept an offer before the Flight_Request is marked "no operator available" (Requirement 23.12).
    These values are fixed in the requirements text. The sponsor should decide whether any of them should become per-Authority configuration under Requirement 18.
27. **Recall match rule and reporting window**: Requirement 25.5 assumes a Detection matches a Ground_Truth_Survey pothole when it lies within the owning Authority's merge distance (default 15 m) of the pothole and was captured within 7 days of the survey date. The 30-day reporting window is counted back from the time of the report request. The Model_Reviewers should confirm both rules, in particular whether 7 days is too long on roads where potholes form or are repaired quickly.
28. **Detection_Cost apportionment**: Requirement 27.4 assumes that each monthly Detection_Cost of a Signal_Source type and Authority is apportioned to Geographic_Units in proportion to the Authority's count of verified Campaign Incidents first detected by that Signal_Source type in each Geographic_Unit. Costs of months that only partly overlap the Campaign period are counted in full. Alternatives include apportioning by km driven or km surveyed. Treasury and the War_Room should confirm the rule.
29. **"No field visit" interpretation**: Requirement 27.5 counts a remote confirmation as having no field visit when no Field_App record (arrival time or photo) linked to the Incident or its Candidate_Incident is timestamped before the Triage_Officer confirmation. Field visits after confirmation, such as the repair crew arriving, do not count. The sponsor should confirm this interpretation.
