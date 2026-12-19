"""Chat data model. Realtime consumers (Django Channels) land in Phase 3."""
from django.conf import settings
from django.db import models

from apps.common.uploads import RandomName

from apps.common.models import BaseModel
from apps.common.validators import validate_upload


class Conversation(BaseModel):
    participants = models.ManyToManyField(
        settings.AUTH_USER_MODEL, related_name="conversations"
    )
    # A conversation is optionally scoped to a booking or a job thread.
    booking = models.ForeignKey(
        "bookings.Booking", null=True, blank=True, on_delete=models.SET_NULL
    )
    job = models.ForeignKey(
        "jobs.Job", null=True, blank=True, on_delete=models.SET_NULL
    )

    def __str__(self):
        return f"Conversation<{self.id}>"


class Message(BaseModel):
    conversation = models.ForeignKey(
        Conversation, on_delete=models.CASCADE, related_name="messages"
    )
    sender = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    body = models.TextField(blank=True)
    attachment = models.FileField(
        upload_to=RandomName("chat"), null=True, blank=True, validators=[validate_upload]
    )
    read_at = models.DateTimeField(null=True, blank=True)

    class Meta(BaseModel.Meta):
        ordering = ("created_at",)  # chronological within a thread
        indexes = [models.Index(fields=["conversation", "created_at"])]


class UserBlock(BaseModel):
    """`blocker` no longer receives messages from `blocked` (and vice versa)."""

    blocker = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="blocks_made")
    blocked = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="blocks_received")

    class Meta(BaseModel.Meta):
        constraints = [models.UniqueConstraint(fields=["blocker", "blocked"], name="uniq_user_block")]

    @classmethod
    def between(cls, a, b):
        """True if either person has blocked the other."""
        return cls.objects.filter(models.Q(blocker=a, blocked=b) | models.Q(blocker=b, blocked=a)).exists()


class ReportReason(models.TextChoices):
    HARASSMENT = "harassment", "Harassment or bullying"
    SCAM = "scam", "Scam or fraud"
    SPAM = "spam", "Spam"
    INAPPROPRIATE = "inappropriate", "Sexual or offensive content"
    OTHER = "other", "Something else"


class ContentReport(BaseModel):
    """A user reporting a chat (or one message) for review by the JobCatch team."""

    reporter = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="reports_made")
    reported_user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
                                      related_name="reports_received")
    conversation = models.ForeignKey(Conversation, null=True, blank=True, on_delete=models.SET_NULL)
    message = models.ForeignKey(Message, null=True, blank=True, on_delete=models.SET_NULL)
    reason = models.CharField(max_length=20, choices=ReportReason.choices)
    details = models.TextField(blank=True)
    is_resolved = models.BooleanField(default=False)

    def __str__(self):
        return f"Report<{self.reason}> {self.reported_user_id}"
