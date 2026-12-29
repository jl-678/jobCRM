from django.db import models


class NetworkingType(models.TextChoices):
    GENERAL_NETWORKING = 'general_networking', 'General networking'
    HIRING_TEAM_OUTREACH = 'hiring_team_outreach', 'Hiring team outreach'
    JOB_NETWORKING = 'job_networking', 'Job/company networking'
    JOB_FOLLOW_UP = 'job_follow_up', 'Job follow-up'
