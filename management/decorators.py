from django.core.exceptions import PermissionDenied
from django.contrib.auth.decorators import login_required
from functools import wraps

def allowed_managers(allowed_groups=[]):
    """Encapsulates execution paths to verify group membership before loading views."""
    def decorator(view_func):
        @wraps(view_func)
        def wrapper_func(request, *args, **kwargs):
            # 1. Enforce strict authentication check first
            if not request.user.is_authenticated:
                raise PermissionDenied
            
            # 2. Superusers bypass all restrictions for emergency maintenance
            if request.user.is_superuser:
                return view_func(request, *args, **kwargs)
                
            # 3. Structural group-matching check
            user_groups = request.user.groups.values_list('name', flat=True)
            if any(group in allowed_groups for group in user_groups):
                return view_func(request, *args, **kwargs)
            else:
                # Throws a hard HTTP 403 Forbidden Error
                raise PermissionDenied 
        return wrapper_func
    return decorator