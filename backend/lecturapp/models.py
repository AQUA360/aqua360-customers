import logging

from django.conf import settings
from django.db import models, transaction
from django.contrib.auth.hashers import make_password, check_password
from django.core.exceptions import ValidationError
import re
import uuid
from django.utils import timezone
from datetime import timedelta

logger = logging.getLogger(__name__)

# Create your models here.

class ReadingOperator(models.Model):
    name = models.CharField(max_length=100, verbose_name="Name")
    surname = models.CharField(max_length=100, verbose_name="Surname")
    username = models.CharField(max_length=50, unique=True, verbose_name="Username")
    password = models.CharField(max_length=255, verbose_name="Password")
    is_active = models.BooleanField(default=True, verbose_name="Active")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="Created at")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="Updated at")

    class Meta:
        verbose_name = "Reading Operator"
        verbose_name_plural = "Reading Operators"
        db_table = 'lecturapp_reading_operator'

    def __str__(self):
        return f"{self.name} {self.surname} ({self.username})"

    def save(self, *args, **kwargs):
        # Hash password only if it's not already hashed
        if self.password and not self.password.startswith('pbkdf2_sha256$'):
            self.password = make_password(self.password)
        super().save(*args, **kwargs)

    def set_password(self, raw_password, keep_token=None):
        """
        Desa la contrasenya xifrada i tanca les sessions de l'operari: revoca tots els seus
        tokens excepte `keep_token` (el de la sessió que fa el canvi, si el fa el mateix operari)
        i n'esborra els intents fallits de login. Si l'operari encara no s'ha desat, només la xifra.
        """
        self.password = make_password(raw_password)
        if self.pk is None:
            return
        # Contrasenya i tokens en una sola transacció, amb la fila bloquejada: un login que
        # comprova la contrasenya antiga (també bloqueja la fila) no crea un token després
        with transaction.atomic():
            ReadingOperator.objects.select_for_update().only('pk').get(pk=self.pk)
            self.save(update_fields=['password'])
            tokens = Token.objects.filter(operator=self)
            if keep_token:
                tokens = tokens.exclude(token=keep_token)
            tokens.delete()
        from .utils.login_lockout_service import reset_login_failures
        reset_login_failures(self.username)

    def check_password(self, raw_password):
        """Check if the provided password matches the stored hash"""
        return check_password(raw_password, self.password)

    def clean(self):
        """Validate the model"""
        super().clean()
        
        # Validate username format (alphanumeric and underscore only)
        if self.username and not re.match(r'^[a-zA-Z0-9_]+$', self.username):
            raise ValidationError({
                'username': 'Username can only contain letters, numbers, and underscores.'
            })
        
        # Validate username length
        if self.username and len(self.username) < 3:
            raise ValidationError({
                'username': 'Username must be at least 3 characters long.'
            })

    @classmethod
    def authenticate(cls, username, password, for_update=False):
        """
        Authenticate a user with username and password.
        Amb `for_update`, bloqueja la fila de l'operari (cal estar dins d'una transacció).
        """
        queryset = cls.objects.select_for_update() if for_update else cls.objects
        try:
            operator = queryset.get(username=username, is_active=True)
            # Mai escriure al log la contrasenya ni el hash.
            if operator.check_password(password):
                return operator
            logger.info("Lecturapp: contrasenya incorrecta per a l'operari %s", operator.pk)
        except cls.DoesNotExist:
            # Mateix cost que amb un usuari existent: el temps de resposta no diu si existeix
            make_password(password)
            logger.info("Lecturapp: intent d'autenticació amb un usuari inexistent o inactiu")
        return None

    def generate_token(self):
        """Generate a new token for this operator"""
        # Delete any existing tokens for this operator
        Token.objects.filter(operator=self).delete()
        
        # Caducitat absoluta: el token no s'allarga amb l'ús, cal tornar a iniciar sessió
        now = timezone.now()
        token = Token.objects.create(
            operator=self,
            token=str(uuid.uuid4()),
            created_at=now,
            expiration_date=now + Token.max_age(),
        )
        return token


class Token(models.Model):
    """Token model for authentication"""
    operator = models.ForeignKey(ReadingOperator, on_delete=models.CASCADE, related_name='tokens')
    token = models.CharField(max_length=255, unique=True, verbose_name="Token")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="Created at")
    expiration_date = models.DateTimeField(verbose_name="Expiration date", null=True, blank=True)

    class Meta:
        verbose_name = "Authentication Token"
        verbose_name_plural = "Authentication Tokens"
        db_table = 'lecturapp_token'

    def __str__(self):
        return f"Token for {self.operator.username}"

    @staticmethod
    def max_age():
        """Durada màxima d'un token des que es crea (LECTURAPP_TOKEN_MAX_AGE_DAYS)."""
        return timedelta(days=getattr(settings, 'LECTURAPP_TOKEN_MAX_AGE_DAYS', 30))

    def is_expired(self):
        """Check if the token is expired"""
        if self.expiration_date is None:
            return True  # Treat tokens without expiration date as expired
        now = timezone.now()
        # També els tokens d'abans d'aquest límit, que s'allargaven 60 dies a cada ús
        if self.created_at and now > self.created_at + self.max_age():
            return True
        return now > self.expiration_date

    @classmethod
    def get_operator_from_token(cls, token_string):
        """Operari del token, si no ha caducat (la caducitat no s'allarga amb l'ús)"""
        try:
            token = cls.objects.get(token=token_string)
            
            # Check if token is expired
            if token.is_expired():
                return None
            
            return token.operator
        except cls.DoesNotExist:
            return None


class AppAnnouncement(models.Model):
    """Avís que els administradors envien a la LecturApp (p. ex. que cal
    actualitzar l'app o una incidència en un carrer). L'app el mostra un sol
    cop a cada dispositiu: recorda quins ja ha ensenyat."""
    KIND_UPDATE = 'update'
    KIND_INFO = 'info'
    KIND_WARNING = 'warning'
    KIND_CHOICES = (
        (KIND_UPDATE, 'Update'),
        (KIND_INFO, 'Information'),
        (KIND_WARNING, 'Warning'),
    )

    title = models.CharField(max_length=150, verbose_name="Title")
    message = models.TextField(blank=True, default='', verbose_name="Message")
    kind = models.CharField(max_length=20, choices=KIND_CHOICES, default=KIND_INFO, verbose_name="Kind")
    # Enllaç opcional que l'app obre amb un botó (p. ex. la botiga per actualitzar)
    link_url = models.URLField(max_length=500, blank=True, default='', verbose_name="Link")
    # Si s'indica, només el reben les apps amb una versió inferior (p. ex. «actualitzeu a la 2.0.0»)
    below_version = models.CharField(max_length=20, blank=True, default='', verbose_name="Only apps below version")
    starts_at = models.DateTimeField(default=timezone.now, verbose_name="Starts at")
    expires_at = models.DateTimeField(null=True, blank=True, verbose_name="Expires at")
    is_active = models.BooleanField(default=True, verbose_name="Active")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="Created at")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="Updated at")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='lecturapp_announcements', verbose_name="Created by",
    )

    class Meta:
        verbose_name = "LecturApp announcement"
        verbose_name_plural = "LecturApp announcements"
        ordering = ['-starts_at', '-id']

    def __str__(self):
        return self.title
