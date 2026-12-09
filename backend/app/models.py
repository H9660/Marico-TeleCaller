"""Registry of every module's ORM models.

Each module owns its tables (modules never read each other's tables). Importing them all
here gives Alembic and test setup one complete `Base.metadata`.
"""


def load_all_models() -> None:
    # Imported for their side effect of registering tables on Base.metadata.
    import app.agent.models  # noqa: F401
    import app.campaigns.models  # noqa: F401
    import app.catalogue.models  # noqa: F401
    import app.followups.models  # noqa: F401
    import app.inventory.models  # noqa: F401
    import app.language.models  # noqa: F401
    import app.orders.models  # noqa: F401
    import app.retailers.models  # noqa: F401
    import app.scenarios.models  # noqa: F401
    import app.telephony.models  # noqa: F401
    import app.voice.models  # noqa: F401
