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
    await db.create_constraints_and_indexes()
    async def query(statement):
        async with db.get_driver().session() as session:
            return await (await session.run(statement)).data()
    foreign=await query("MATCH(f:Flight) WHERE NOT f.id STARTS WITH 'g1-' RETURN count(f) AS n")
    assert foreign[0]['n']==0, 'RC15 requires a disposable synthetic graph'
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
    await db.create_constraints_and_indexes()
    async def query(statement):
        async with db.get_driver().session() as session:
            return await (await session.run(statement)).data()
    foreign=await query("MATCH(f:Flight) WHERE NOT f.id STARTS WITH 'g1-' RETURN count(f) AS n")
    assert foreign[0]['n']==0, 'RC15 requires a disposable synthetic graph'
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


def test_restart_bootstrap_skips_covered_scans_and_preserves_advancing_observations():
    run("passenger-service", '''
import asyncio
from db import neo4j as db
from services.baggage_observations import bootstrap
from _common import outbox

async def main():
    await db.init_neo4j()
    await db.create_constraints_and_indexes()
    async def query(statement):
        async with db.get_driver().session() as session:
            return await (await session.run(statement)).data()
    foreign=await query("MATCH(f:Flight) WHERE NOT f.id STARTS WITH 'g1-' RETURN count(f) AS n")
    assert foreign[0]['n']==0, 'RC15 requires a disposable synthetic graph'
    try:
        await bootstrap()
        await query("CREATE (:Flight {id:'g1-rc15-cover',direction:'arrival'})")
        await query("MATCH(f:Flight {id:'g1-rc15-cover'}) UNWIND range(1,1000) AS n "
            "CREATE(p:Passenger {id:'g1-rc15-cover-p'+toString(n),status:'booked',location_zone:'remote-origin'}) "
            "CREATE(b:Baggage {id:'g1-rc15-cover-b'+toString(n),status:'collected', "
            "last_scan_at:'2100-01-01T12:00:00',last_scan_zone:'arrival-belt-3'}) "
            "CREATE(p)-[:CARRIES]->(b)-[:LOADED_ON]->(f) "
            "CREATE(:PassengerBaggageObservation {id:p.id,flight_id:f.id, "
            "observed_at:b.last_scan_at,collected_at:b.last_scan_at})")
        before=await query("MATCH(o:PassengerOutbox) RETURN count(o) AS n")
        assert await bootstrap()==0
        assert await query("MATCH(o:PassengerOutbox) RETURN count(o) AS n")==before
        await query("MATCH(o:PassengerBaggageObservation) WHERE o.id STARTS WITH 'g1-rc15-cover' DELETE o")
        runtime=await query("MATCH(s:PassengerRuntime {id:'latest'}) RETURN coalesce(s.revision,0) AS revision")
        original=outbox.stage_outbox
        async def fail(*args):
            await original(*args)
            raise RuntimeError('injected bootstrap outbox failure')
        outbox.stage_outbox=fail
        try:
            await bootstrap()
            raise AssertionError('expected bootstrap rollback')
        except RuntimeError as exc:
            assert 'injected bootstrap' in str(exc)
        finally:
            outbox.stage_outbox=original
        assert await query("MATCH(s:PassengerRuntime {id:'latest'}) RETURN coalesce(s.revision,0) AS revision")==runtime
        assert (await query("MATCH(o:PassengerBaggageObservation) WHERE o.id STARTS WITH 'g1-rc15-cover' RETURN count(o) AS n"))[0]['n']==0
        assert await query("MATCH(o:PassengerOutbox) RETURN count(o) AS n")==before
        assert await bootstrap()==1000
        assert await bootstrap()==0
        after=await query("MATCH(s:PassengerRuntime {id:'latest'}) RETURN coalesce(s.revision,0) AS revision")
        assert after[0]['revision']-runtime[0]['revision']==2
        assert (await query("MATCH(o:PassengerOutbox) RETURN count(o) AS n"))[0]['n']==before[0]['n']+1000
        await query("MATCH(b:Baggage {id:'g1-rc15-cover-b1'}) SET b.last_scan_at='2100-01-01T11:00:00'")
        assert await bootstrap()==1
        row=(await query("MATCH(o:PassengerBaggageObservation {id:'g1-rc15-cover-p1'}) RETURN properties(o) AS o"))[0]['o']
        assert row['collected_at']=='2100-01-01T11:00:00'
        assert row['observed_at']=='2100-01-01T12:00:00'
        await query("MATCH(b:Baggage {id:'g1-rc15-cover-b1'}) SET b.status='on_carousel', "
            "b.last_scan_at='2100-01-01T14:00:00',b.last_scan_zone='arrival-belt-4'")
        assert await bootstrap()==1
        assert await bootstrap()==0
        row=(await query("MATCH(o:PassengerBaggageObservation {id:'g1-rc15-cover-p1'}) RETURN properties(o) AS o"))[0]['o']
        assert row['collected_at']=='2100-01-01T11:00:00'
        assert row['carousel_at']==row['observed_at']=='2100-01-01T14:00:00'
        assert row['carousel_zone']=='carousel-4'
        assert (await query("MATCH(p:Passenger {id:'g1-rc15-cover-p1'}) RETURN p.location_zone AS zone"))[0]['zone']=='remote-origin'
    finally:
        await query("MATCH(n) WHERE n.id CONTAINS 'g1-rc15-cover' DETACH DELETE n")
        await db.close_neo4j()
asyncio.run(main())
''')
