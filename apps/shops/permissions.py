from rest_framework.permissions import BasePermission

from .models import ShopMembership


class ShopMembershipPermission(BasePermission):
    """Require membership in the active shop selected for this request."""

    message = "You do not have access to an active shop."

    allowed_roles = {
        ShopMembership.Role.OWNER,
        ShopMembership.Role.ADMIN,
        ShopMembership.Role.STAFF,
    }

    def has_permission(self, request, view):
        if not request.user or not request.user.is_authenticated:
            return False

        memberships = ShopMembership.objects.select_related("shop").filter(
            user=request.user,
            shop__is_active=True,
        )
        shop_id = request.query_params.get("shop_id")

        if shop_id is not None:
            if not shop_id.isdecimal():
                return False
            membership = memberships.filter(shop_id=shop_id).first()
        else:
            matches = list(memberships[:2])
            if len(matches) > 1:
                self.message = (
                    "Specify shop_id when you belong to multiple active shops."
                )
            membership = matches[0] if len(matches) == 1 else None

        if membership is None or membership.role not in self.allowed_roles:
            return False

        request.shop = membership.shop
        request.shop_membership = membership
        return True


class ShopWritePermission(ShopMembershipPermission):
    allowed_roles = {
        ShopMembership.Role.OWNER,
        ShopMembership.Role.ADMIN,
    }
