"""Formulaires du back-office : clients (invitation, édition, affectation), portefeuilles, halte.

Les règles du PRD y sont tenues côté formulaire, pas en erreur 500 : un e-mail déjà pris est
refusé à l'invitation, un client qui a déjà un portefeuille ne peut en recevoir un second
sans cocher « remplacer » (§5.1.1, §8.2), une halte sans raison de trois caractères est
refusée avant d'atteindre la file de jobs (§5.1.3).
"""

from __future__ import annotations

from django import forms
from django.db.models import Q

from apps.accounts.models import ClientProfile, User
from apps.portfolios.models import Portfolio

TEXT = {"class": "input"}
AREA = {"class": "input", "rows": 3}


class ClientInviteForm(forms.Form):
    """Créer un client : identité, société, note interne → compte inactif + invitation."""

    email = forms.EmailField(
        label="Adresse e-mail",
        widget=forms.EmailInput(attrs={**TEXT, "autocomplete": "off", "placeholder": "client@exemple.com"}),
        help_text="Identifiant de connexion — l'invitation part à cette adresse.",
    )
    first_name = forms.CharField(
        label="Prénom", max_length=150, required=False, widget=forms.TextInput(attrs=TEXT)
    )
    last_name = forms.CharField(
        label="Nom", max_length=150, required=False, widget=forms.TextInput(attrs=TEXT)
    )
    company = forms.CharField(
        label="Société", max_length=200, required=False, widget=forms.TextInput(attrs=TEXT)
    )
    notes = forms.CharField(
        label="Note interne",
        required=False,
        widget=forms.Textarea(attrs=AREA),
        help_text="Jamais visible par le client.",
    )

    def clean_email(self) -> str:
        email = self.cleaned_data["email"].strip().lower()
        if User.objects.filter(email__iexact=email).exists():
            raise forms.ValidationError("Un compte existe déjà pour cette adresse.")
        return email


class ClientEditForm(forms.Form):
    """Éditer un client : l'état civil sur le compte, les coordonnées sur le profil."""

    first_name = forms.CharField(
        label="Prénom", max_length=150, required=False, widget=forms.TextInput(attrs=TEXT)
    )
    last_name = forms.CharField(
        label="Nom", max_length=150, required=False, widget=forms.TextInput(attrs=TEXT)
    )
    company = forms.CharField(
        label="Société", max_length=200, required=False, widget=forms.TextInput(attrs=TEXT)
    )
    phone = forms.CharField(
        label="Téléphone", max_length=40, required=False, widget=forms.TextInput(attrs=TEXT)
    )
    notes = forms.CharField(label="Note interne", required=False, widget=forms.Textarea(attrs=AREA))

    PROFILE_FIELDS = ["company", "phone", "notes"]
    USER_FIELDS = ["first_name", "last_name"]

    def __init__(self, *args, user: User, **kwargs):
        self.user = user
        self.profile = ClientProfile.objects.filter(user=user).first()
        super().__init__(*args, **kwargs)
        for name in self.USER_FIELDS:
            self.fields[name].initial = getattr(user, name)
        if self.profile is not None:
            for name in self.PROFILE_FIELDS:
                self.fields[name].initial = getattr(self.profile, name)

    def save(self) -> User:
        for name in self.USER_FIELDS:
            setattr(self.user, name, self.cleaned_data[name])
        self.user.save(update_fields=self.USER_FIELDS)
        profile, _ = ClientProfile.objects.get_or_create(user=self.user)
        for name in self.PROFILE_FIELDS:
            setattr(profile, name, self.cleaned_data[name])
        profile.save(update_fields=self.PROFILE_FIELDS)
        self.profile = profile
        return self.user


class AssignPortfolioForm(forms.Form):
    """Affecter un portefeuille à un client — un client = un portefeuille (PRD §8.2).

    Seuls les portefeuilles libres (et celui déjà affecté au client) sont proposés ; s'il en
    a déjà un, il faut cocher « remplacer » pour en changer.
    """

    portfolio = forms.ModelChoiceField(
        label="Portefeuille",
        queryset=Portfolio.objects.none(),
        widget=forms.Select(attrs={"class": "input"}),
    )
    replace = forms.BooleanField(label="Remplacer le portefeuille actuel", required=False)

    def __init__(self, *args, client: User, **kwargs):
        self.client = client
        self.current = Portfolio.objects.filter(client=client).first()
        super().__init__(*args, **kwargs)
        self.fields["portfolio"].queryset = (
            Portfolio.objects.filter(Q(client__isnull=True) | Q(client=client))
            .select_related("client")
            .order_by("name")
        )
        if self.current is not None:
            self.fields["portfolio"].initial = self.current.pk
            self.fields["replace"].label = f"Remplacer le portefeuille actuel ({self.current})"

    def clean(self):
        cleaned = super().clean()
        chosen = cleaned.get("portfolio")
        if chosen and self.current and chosen.pk != self.current.pk and not cleaned.get("replace"):
            raise forms.ValidationError(
                "Ce client a déjà un portefeuille — cochez « remplacer » pour en changer."
            )
        return cleaned


class PortfolioForm(forms.ModelForm):
    """Mapping d'un fonds : nom d'affichage, description, client, devise, options (PRD §5.1.2)."""

    class Meta:
        model = Portfolio
        fields = [
            "name",
            "display_name",
            "description",
            "base_currency",
            "client",
            "is_active",
            "auto_sync",
            "show_tournament",
        ]
        widgets = {
            "name": forms.TextInput(attrs={**TEXT, "placeholder": "momentum-cac40"}),
            "display_name": forms.TextInput(attrs=TEXT),
            "description": forms.Textarea(attrs=AREA),
            "base_currency": forms.Select(attrs={"class": "input"}),
            "client": forms.Select(attrs={"class": "input"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["client"].queryset = User.objects.filter(role=User.Role.CLIENT).order_by("email")
        self.fields["client"].required = False
        self.fields["client"].empty_label = "— non affecté —"

    def clean_client(self):
        client = self.cleaned_data.get("client")
        if client is not None:
            clash = Portfolio.objects.filter(client=client).exclude(pk=self.instance.pk).first()
            if clash is not None:
                raise forms.ValidationError(
                    f"Ce client a déjà un portefeuille ({clash}) — retirez-le d'abord de ce client."
                )
        return client


class HaltForm(forms.Form):
    """Halte d'un fonds (PRD §5.1.3) : la raison est obligatoire, trois caractères au moins.

    Elle part dans `Job.payload`, se lit dans le journal d'audit (`job.halt.requested`) et
    s'écrit telle quelle dans le kill-switch du fonds côté API.
    """

    reason = forms.CharField(
        label="Raison de la halte",
        min_length=3,
        max_length=200,
        widget=forms.TextInput(attrs={**TEXT, "placeholder": "ex. drawdown -8 % sur 3 séances"}),
        error_messages={
            "required": "La raison est obligatoire : le kill-switch doit pouvoir se lire.",
            "min_length": "Trois caractères au moins.",
        },
        help_text="Journalisée, et écrite dans le kill-switch du fonds côté API.",
    )

    def clean_reason(self) -> str:
        """Une raison sur une ligne, espaces resserrés : elle se lit dans l'audit et l'API."""
        return " ".join(self.cleaned_data["reason"].split())
