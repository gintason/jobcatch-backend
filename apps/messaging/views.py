"""
Conversations & message history (REST).

Live delivery is over WebSockets (see consumers.py); REST-sent messages are also
broadcast to the socket group so a mix of REST and WS clients stays in sync.
"""
from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from django.utils import timezone
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from rest_framework.exceptions import ValidationError

from .models import ContentReport, Conversation, Message, ReportReason, UserBlock
from .serializers import (
    ConversationCreateSerializer,
    ConversationSerializer,
    MessageCreateSerializer,
    MessageSerializer,
)


BLOCKED_MSG = "You can't message this person."


def _other(conv, user):
    return next((u for u in conv.participants.all() if u.pk != user.pk), None)


def _notify_moderators(report):
    """Every report reaches the team (in-app + support inbox) so it is acted on within 24 h."""
    from django.conf import settings
    from django.core.mail import send_mail

    from apps.accounts.models import User, UserRole
    from apps.notifications.models import Notification

    title = f"Chat report: {report.get_reason_display()}"
    body = f"{report.reporter.full_name} reported {report.reported_user.full_name}. {report.details[:200]}"
    Notification.objects.bulk_create([
        Notification(user=a, kind="admin_review", title=title, body=body, data={"content_report_id": str(report.id)})
        for a in User.objects.filter(role=UserRole.ADMIN, is_staff=True, is_active=True)])
    to = getattr(settings, "COMPLAINTS_NOTIFY_EMAIL", "")
    if to:
        try:
            send_mail(f"[JobCatch] {title}", f"{body}\n\nReview it in the Django admin → Content reports.",
                      None, [to], fail_silently=True)
        except Exception:  # noqa: BLE001 — never lose the report over email
            pass


def _broadcast(conversation_id, message_dict):
    layer = get_channel_layer()
    if layer:
        async_to_sync(layer.group_send)(
            f"chat_{conversation_id}", {"type": "chat.message", "message": message_dict}
        )


class ConversationViewSet(viewsets.ModelViewSet):
    http_method_names = ["get", "post", "head", "options"]
    serializer_class = ConversationSerializer

    def get_queryset(self):
        return (Conversation.objects
                .filter(participants=self.request.user)
                .prefetch_related("participants")
                .distinct())

    def create(self, request, *args, **kwargs):
        """
        Get-or-create: two people talking about the same booking/job share ONE
        thread. Creating a fresh Conversation per request would put each party
        in a separate room where neither sees the other's messages.
        """
        ser = ConversationCreateSerializer(data=request.data, context={"request": request})
        ser.is_valid(raise_exception=True)
        other = ser.validated_data["participant"]
        if UserBlock.between(request.user, other):
            raise ValidationError({"detail": BLOCKED_MSG, "code": "blocked"})
        booking = ser.validated_data.get("booking")
        job = ser.validated_data.get("job")

        existing = (
            Conversation.objects
            .filter(booking=booking, job=job)
            .filter(participants=request.user)
            .filter(participants=other)
            .distinct()
            .first()
        )
        conv = existing or Conversation.objects.create(booking=booking, job=job)
        if existing is None:
            conv.participants.add(request.user, other)

        return Response(
            ConversationSerializer(conv, context={"request": request}).data,
            status=status.HTTP_200_OK if existing else status.HTTP_201_CREATED,
        )

    @action(detail=True, methods=["get", "post"])
    def messages(self, request, pk=None):
        conv = self.get_object()  # 404 unless caller is a participant (queryset-scoped)

        if request.method == "POST":
            other = _other(conv, request.user)
            if other and UserBlock.between(request.user, other):
                raise ValidationError({"detail": BLOCKED_MSG, "code": "blocked"})
            ser = MessageCreateSerializer(data=request.data)
            ser.is_valid(raise_exception=True)
            msg = ser.save(conversation=conv, sender=request.user)
            _broadcast(conv.id, {
                "id": str(msg.id), "sender_email": request.user.email,
                "body": msg.body, "created_at": msg.created_at.isoformat(),
            })
            return Response(MessageSerializer(msg).data, status=status.HTTP_201_CREATED)

        # GET: mark received-unread as read, then return history.
        conv.messages.filter(read_at__isnull=True).exclude(sender=request.user).update(
            read_at=timezone.now()
        )
        page = self.paginate_queryset(conv.messages.all())
        return self.get_paginated_response(MessageSerializer(page, many=True).data)

    @action(detail=True, methods=["post"])
    def block(self, request, pk=None):
        """Block the other person in this chat: neither of you can message the other."""
        other = _other(self.get_object(), request.user)
        if other:
            UserBlock.objects.get_or_create(blocker=request.user, blocked=other)
        return Response({"blocked": True})

    @action(detail=True, methods=["post"])
    def unblock(self, request, pk=None):
        other = _other(self.get_object(), request.user)
        if other:
            UserBlock.objects.filter(blocker=request.user, blocked=other).delete()
        return Response({"blocked": False})

    @action(detail=True, methods=["post"])
    def report(self, request, pk=None):
        """POST {reason, details?, message?, block?} — report this chat (and optionally block)."""
        conv = self.get_object()
        other = _other(conv, request.user)
        if other is None:
            raise ValidationError({"detail": "There's no one to report in this chat."})
        reason = request.data.get("reason")
        if reason not in ReportReason.values:
            raise ValidationError({"reason": "Choose a reason."})
        message = None
        if request.data.get("message"):
            message = conv.messages.filter(pk=request.data["message"]).first()
        report = ContentReport.objects.create(
            reporter=request.user, reported_user=other, conversation=conv, message=message, reason=reason,
            details=str(request.data.get("details") or "")[:2000])
        blocked = str(request.data.get("block", "true")).lower() in ("1", "true", "yes")
        if blocked:
            UserBlock.objects.get_or_create(blocker=request.user, blocked=other)
        _notify_moderators(report)
        return Response({"reported": True, "blocked": blocked}, status=status.HTTP_201_CREATED)
