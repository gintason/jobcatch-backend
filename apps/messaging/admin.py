from django.contrib import admin

from .models import ContentReport, Conversation, Message, UserBlock

admin.site.register(Conversation)
admin.site.register(Message)
admin.site.register(UserBlock)


@admin.register(ContentReport)
class ContentReportAdmin(admin.ModelAdmin):
    list_display = ("created_at", "reason", "reporter", "reported_user", "is_resolved")
    list_filter = ("is_resolved", "reason")
    search_fields = ("reporter__email", "reported_user__email", "details")
