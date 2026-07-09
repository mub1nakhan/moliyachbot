from django.db import models
from users.models import TelegramUser


class Wallet(models.Model):
    """
    Each user has exactly one wallet (OneToOne relationship).
    Balance is updated atomically every time a Transaction is saved.
    """
    user = models.OneToOneField(
        TelegramUser,
        on_delete=models.CASCADE,
        related_name="wallet",
        help_text="The owner of this wallet."
    )
    balance = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        default=0.00,
        help_text="Current balance in UZS (sum)."
    )
    updated_at = models.DateTimeField(
        auto_now=True,
        help_text="Last time the balance was updated."
    )

    class Meta:
        verbose_name = "Wallet"
        verbose_name_plural = "Wallets"

    def __str__(self):
        return f"Wallet of {self.user} → {self.balance:,.0f} so'm"


class Transaction(models.Model):
    """
    A single financial event (income or expense).
    'kirim'  = income  (adds to wallet balance)
    'chiqim' = expense (subtracts from wallet balance)
    """

    class TransactionType(models.TextChoices):
        INCOME = "kirim", "Kirim (Daromad)"
        EXPENSE = "chiqim", "Chiqim (Xarajat)"

    user = models.ForeignKey(
        TelegramUser,
        on_delete=models.CASCADE,
        related_name="transactions",
        help_text="The user who made this transaction."
    )
    amount = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        help_text="Transaction amount in UZS."
    )
    type = models.CharField(
        max_length=10,
        choices=TransactionType.choices,
        help_text="Income (kirim) or Expense (chiqim)."
    )
    category = models.CharField(
        max_length=100,
        help_text="Category parsed by AI (e.g., Ovqat, Transport, Maosh)."
    )
    comment = models.TextField(
        blank=True,
        default="",
        help_text="Optional extra detail parsed by AI from the user's message."
    )
    created_at = models.DateTimeField(
        auto_now_add=True,
        help_text="When this transaction was recorded."
    )

    class Meta:
        verbose_name = "Transaction"
        verbose_name_plural = "Transactions"
        ordering = ["-created_at"]

    def __str__(self):
        direction = "+" if self.type == self.TransactionType.INCOME else "-"
        return f"{self.user} | {direction}{self.amount:,.0f} so'm | {self.category}"
    