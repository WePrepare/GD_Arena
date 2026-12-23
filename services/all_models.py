"""Import every model module so `Base.metadata` is complete (migrations, tests)."""

from services.auth import models as _auth  # noqa: F401
from services.briefs import models as _briefs  # noqa: F401
from services.coaching import models as _coaching  # noqa: F401
from services.evaluation import models as _evaluation  # noqa: F401
from services.eventlog import models as _eventlog  # noqa: F401
from services.notifications import models as _notifications  # noqa: F401
from services.observability import models as _observability  # noqa: F401
from services.privacy import models as _privacy  # noqa: F401
from services.session import models as _session  # noqa: F401
from services.speech import models as _speech  # noqa: F401
