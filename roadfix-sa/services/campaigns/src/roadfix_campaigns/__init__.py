"""Campaign_Manager (Requirements 2.1-2.10).

* :mod:`~roadfix_campaigns.rules`: pure rules: definition validation with per-field errors, the
  SAST window of a Campaign and its status transitions.
* :mod:`~roadfix_campaigns.inclusion`: the Campaign Incident rule (pure, as SQL and as queries)
  and the freeze of Campaign Incidents at close; shared with the dashboard aggregation worker
  and the metrics API.
* :mod:`~roadfix_campaigns.service`: creation, creation notices to the Roads_Managers of
  Authorities owning Road_Segments in scope, participation, and status transitions.
* :mod:`~roadfix_campaigns.api` and :mod:`~roadfix_campaigns.tasks`: endpoints and Celery Beat timers.

The database side is Alembic revision ``0016`` in ``db/migrations``.
"""

from roadfix_campaigns.api import create_campaign_router
from roadfix_campaigns.inclusion import (
    INCLUSION_CONDITION,
    INCLUSION_EXPRESSION,
    CampaignIncidentRef,
    FrozenIncident,
    campaign_inclusion,
    campaign_incidents,
    campaigns_including,
    freeze_campaign_incidents,
    frozen_incidents,
)
from roadfix_campaigns.rules import (
    CampaignDefinitionIn,
    CampaignTargetIn,
    CampaignWindow,
    FieldError,
    campaign_window,
    definition_errors,
    due_status,
    initial_status,
    target_value_error,
)
from roadfix_campaigns.service import (
    CAMPAIGN_ACTOR,
    AuthorityNotFound,
    Campaign,
    CampaignNotFound,
    CampaignNotification,
    CampaignNotifier,
    CampaignParticipant,
    CampaignRejected,
    CampaignScopeUnit,
    CampaignService,
    CampaignTarget,
    CampaignTransition,
    InMemoryCampaignNotifier,
    ParticipationRejected,
    ParticipationRejectionReason,
    authorities_in_scope,
    load_campaign,
    parse_definition,
)

__all__ = [
    "CAMPAIGN_ACTOR",
    "INCLUSION_CONDITION",
    "INCLUSION_EXPRESSION",
    "AuthorityNotFound",
    "Campaign",
    "CampaignDefinitionIn",
    "CampaignIncidentRef",
    "CampaignNotFound",
    "CampaignNotification",
    "CampaignNotifier",
    "CampaignParticipant",
    "CampaignRejected",
    "CampaignScopeUnit",
    "CampaignService",
    "CampaignTarget",
    "CampaignTargetIn",
    "CampaignTransition",
    "CampaignWindow",
    "FieldError",
    "FrozenIncident",
    "InMemoryCampaignNotifier",
    "ParticipationRejected",
    "ParticipationRejectionReason",
    "authorities_in_scope",
    "campaign_inclusion",
    "campaign_incidents",
    "campaign_window",
    "campaigns_including",
    "create_campaign_router",
    "definition_errors",
    "due_status",
    "freeze_campaign_incidents",
    "frozen_incidents",
    "initial_status",
    "load_campaign",
    "parse_definition",
    "target_value_error",
]
