"""Real startup query and inbound repository regressions on built images."""
import os
import subprocess

import pytest

from tests.live_transactions.test_domain_transactions import ROOT

pytestmark = pytest.mark.skipif(
    os.getenv("G1_DISPOSABLE_STACK") != "1", reason="Disposable G1 stack required",
)


def run(service: str, source: str) -> None:
    result = subprocess.run(
        ["docker", "compose", "run", "--rm", "-T", "--no-deps", service, "python", "-c", source],
        cwd=ROOT, text=True, capture_output=True, timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_real_startup_seed_query_handles_empty_manifest_and_legacy_days():
    run("sim-orchestrator", '''
import asyncio
from datetime import date
from db import neo4j as db
from services.seeder import _day_already_seeded

async def main():
    await db.init_neo4j()
    async def query(statement):
        async with db.get_driver().session() as session:
            await (await session.run(statement)).consume()
    try:
        assert not await _day_already_seeded(date(2900, 1, 1))
        await query("CREATE (:SeedDay {id:'2900-01-01',ready:false})")
        assert not await _day_already_seeded(date(2900, 1, 1))
        await query("MATCH (d:SeedDay {id:'2900-01-01'}) SET d.ready=true")
        assert await _day_already_seeded(date(2900, 1, 1))
        await query("CREATE (:Flight {id:'g1-rc15-legacy',scheduled_time:'2900-01-02T12:00:00'})")
        assert await _day_already_seeded(date(2900, 1, 2))
    finally:
        await query("MATCH(d:SeedDay {id:'2900-01-01'}) DETACH DELETE d")
        await query("MATCH(f:Flight {id:'g1-rc15-legacy'}) DETACH DELETE f")
        await db.close_neo4j()
asyncio.run(main())
''')


def test_real_inbound_airborne_repository_commits_fact_and_fences_replay():
    run("passenger-service", '''
import asyncio
from datetime import datetime
from db import neo4j as db

async def main():
    await db.init_neo4j()
    async def query(statement):
        async with db.get_driver().session() as session:
            return await (await session.run(statement)).data()
    try:
        await query("CREATE (:Passenger {id:'g1-rc15-inbound',status:'booked'})")
        groups=[{'ids':['g1-rc15-inbound'],'status':'airborne','zone':'in-flight'}]
        facts=[{'id':'g1-rc15-fact','document':{
            'event_type':'PassengerStatusChanged','payload':{'passenger_id':'g1-rc15-inbound','new_status':'airborne'}}}]
        now=datetime(2100,1,1,12)
        assert await db.apply_status_change_atomic('g1-rc15-input',groups,facts,now)
        before=await query("MATCH(p:Passenger {id:'g1-rc15-inbound'}) RETURN properties(p) AS p")
        assert before[0]['p']['status']=='airborne'
        assert before[0]['p']['location_zone']=='in-flight'
        assert before[0]['p']['airborne_at']==now.isoformat()
        assert not await db.apply_status_change_atomic('g1-rc15-input',groups,facts,now)
        assert await query("MATCH(p:Passenger {id:'g1-rc15-inbound'}) RETURN properties(p) AS p")==before
        assert (await query("MATCH(o:PassengerOutbox {id:'g1-rc15-fact'}) RETURN count(o) AS n"))[0]['n']==1
        assert (await query("MATCH(i:PassengerInbox {id:'g1-rc15-input'}) RETURN count(i) AS n"))[0]['n']==1
    finally:
        await query("MATCH(n) WHERE n.id IN ['g1-rc15-inbound','g1-rc15-fact','g1-rc15-input'] DETACH DELETE n")
        await db.close_neo4j()
asyncio.run(main())
''')
