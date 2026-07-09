from django.db import models


class TelegramUser(models.Model):
    """
    Represents a Telegram user who interacts with the bot.
    Uses telegram_id as the primary key to avoid duplicate user creation.
    """
    telegram_id = models.BigIntegerField(
        primary_key=True,
        help_text="Telegram's unique user ID (never changes, safe as PK)."
    )
    username = models.CharField(
        max_length=255,
        blank=True,
        null=True,
        help_text="Telegram @username (optional, user may not have one)."
    )
    first_name = models.CharField(
        max_length=255,
        blank=True,
        null=True,
        help_text="User's first name from Telegram profile."
    )
    created_at = models.DateTimeField(
        auto_now_add=True,
        help_text="Timestamp when this user first started the bot."
    )

    class Meta:
        verbose_name = "Telegram User"
        verbose_name_plural = "Telegram Users"
        ordering = ["-created_at"]

    def __str__(self):
        display = self.username or self.first_name or str(self.telegram_id)
        return f"@{display} ({self.telegram_id})"