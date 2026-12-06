"""Flask route blueprints."""

from dashboard.routes.categories import bp as categories_bp
from dashboard.routes.keys import bp as keys_bp
from dashboard.routes.prices import bp as prices_bp
from dashboard.routes.projects import bp as projects_bp
from dashboard.routes.tasks import bp as tasks_bp
from dashboard.routes.usage import bp as usage_bp
from dashboard.routes.users import bp as users_bp
from dashboard.routes.wiki import bp as wiki_bp

__all__ = [
    "categories_bp",
    "keys_bp",
    "prices_bp",
    "projects_bp",
    "tasks_bp",
    "usage_bp",
    "users_bp",
    "wiki_bp",
]
