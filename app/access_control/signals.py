"""Revoke existing browser credentials after a normal Django password change."""

from django.contrib.auth import get_user_model
from django.db.models.signals import post_save, pre_save
from django.dispatch import receiver
from knox.models import get_token_model


@receiver(pre_save, sender=get_user_model(), dispatch_uid="woowang.detect_password_change")
def password_will_change(sender, instance, raw=False, update_fields=None, **kwargs):
    instance._woowang_password_changed = False
    if raw or instance.pk is None or update_fields is not None and "password" not in update_fields:
        return
    previous = sender.objects.filter(pk=instance.pk).values_list("password", flat=True).first()
    instance._woowang_password_changed = previous is not None and previous != instance.password


@receiver(post_save, sender=get_user_model(), dispatch_uid="woowang.revoke_after_password_change")
def password_did_change(sender, instance, raw=False, **kwargs):
    if not raw and getattr(instance, "_woowang_password_changed", False):
        get_token_model().objects.filter(user=instance).delete()
        instance._woowang_password_changed = False
