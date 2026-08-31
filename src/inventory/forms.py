"""What the warehouse types on the intermediate page of each stock action.

Two forms rather than one with a switch: they ask different questions and accept
different numbers. A delivery of nothing is not a delivery, and the ledger would refuse
the movement anyway (`movement_quantity_positive`), so a receipt starts at one. A shelf
counted and found empty is an ordinary answer, so a stocktake starts at zero -- and it is
the difference against the ledger, not this number, that becomes the movement.
"""

from django import forms
from django.utils.translation import gettext_lazy as _


class ReceiveStockForm(forms.Form):
    quantity = forms.IntegerField(min_value=1, label=_("Quantity received"))
    # The ledger's own note column, which is the only place a movement records where it
    # came from: a delivery note number belongs here and nowhere else (ADR 0003).
    note = forms.CharField(max_length=255, required=False, label=_("Note"))


class StocktakeForm(forms.Form):
    counted_quantity = forms.IntegerField(min_value=0, label=_("Counted quantity"))
    note = forms.CharField(max_length=255, required=False, label=_("Note"))
