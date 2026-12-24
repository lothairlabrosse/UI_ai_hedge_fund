"""Formulaires des écrans d'authentification : choix du mot de passe sur invitation (S1).

Les formulaires du back-office (création de client, mapping de portefeuille) vivent dans
`apps.admin_ui.forms` : ils ne servent qu'à l'administration.
"""

from __future__ import annotations

from django import forms
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError

PASSWORD_WIDGET = forms.PasswordInput(attrs={"class": "input", "autocomplete": "new-password"})


class SetPasswordForm(forms.Form):
    """Premier mot de passe d'un compte invité : deux champs, validateurs Django (PRD §8.1).

    `user` sert au validateur de similarité (`UserAttributeSimilarityValidator`) : passer
    l'instance, sinon un mot de passe proche de l'e-mail passerait.
    """

    new_password1 = forms.CharField(label="Mot de passe", widget=PASSWORD_WIDGET, strip=False)
    new_password2 = forms.CharField(label="Confirmation", widget=PASSWORD_WIDGET, strip=False)

    def __init__(self, *args, user=None, **kwargs):
        self.user = user
        super().__init__(*args, **kwargs)

    def clean(self):
        cleaned = super().clean()
        first, second = cleaned.get("new_password1"), cleaned.get("new_password2")
        if not first or not second:
            return cleaned
        if first != second:
            self.add_error("new_password2", "Les deux mots de passe ne correspondent pas.")
            return cleaned
        try:
            validate_password(first, self.user)
        except ValidationError as error:
            self.add_error("new_password1", error)
        return cleaned
