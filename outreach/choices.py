from django.db import models


class Stage(models.TextChoices):
    UNSPECIFIED = '', 'Unspecified'
    TOUCH_1 = 'touch_1', 'Touch 1 — Professional introduction'
    TOUCH_2 = 'touch_2', 'Touch 2 — Personal follow-up'
    TOUCH_3 = 'touch_3', 'Touch 3 — Value-added follow-up (optional)'
    OTHER = 'other', 'Other — General correspondence'


TOUCHES = (Stage.TOUCH_1, Stage.TOUCH_2, Stage.TOUCH_3)
TERMINAL_JOBS = ('closed',)
