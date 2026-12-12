"""Curated OSS starter employees, using the same seed and portable graph contracts."""
import json


def default_staff():
    from app.db.staffdeck_seed import DEFAULT_AGENT_IDS, FIXTURE_PATH

    profiles = json.loads(FIXTURE_PATH.read_text(encoding='utf-8'))['agent_profiles']
    agents = {row['id']: row for row in profiles}
    return [{'key': key, 'name': agents[agent_id]['name'],
             'description': agents[agent_id]['description'],
             'persona_prompt': agents[agent_id].get('persona_prompt') or '',
             'harness_max_actions': 32}
            for key, agent_id in DEFAULT_AGENT_IDS.items()]


def default_resource_graph(staff_by_id):
    """Normalize the shipped curated fixture in isolation, never read a live database.

    Reuse seed schema upgrades and export validation. No users, models, sessions,
    scheduled tasks or credentials enter this graph.
    """
    from sqlmodel import Session, SQLModel, create_engine

    from app.db.staffdeck_seed import TENANT_ID, seed_staffdeck_admin_gallery

    from .resources import export_local

    engine = create_engine('sqlite://')
    try:
        SQLModel.metadata.create_all(engine)
        with Session(engine) as db:
            seed_staffdeck_admin_gallery(db, include_expanded=False)
            db.flush()
            graph = export_local(db, TENANT_ID, list(staff_by_id))
            for profile in graph['records']['AgentProfile']:
                spec = staff_by_id[profile['id']]
                for field in ('name', 'description', 'persona_prompt', 'harness_max_actions'):
                    if field in spec:
                        profile[field] = spec[field]
            graph['records'].pop('ModelConfig', None)
            graph['records'].pop('AgentModelBinding', None)
            return graph
    finally:
        engine.dispose()
