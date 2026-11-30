import asyncio
from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

import httpx
from fastapi.testclient import TestClient

from backend.app import create_app

AUTH=("owner","fixture-password-long-enough")
WRITE={"X-CriderCloud":"upload"}
class CloudTests(unittest.TestCase):
    def setUp(self):
        temp=TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
        self.app=create_app(self.root,AUTH[1],quota=1200,limit=800,reserve=0)
        self.client=TestClient(self.app)
    def put(self,target, name,data,**params):
        return target.post("/api/files",params={"name":name,**params},content=data,auth=AUTH,headers=WRITE)

    def test_auth_required_for_every_route_and_write_header(self):
        with self.client as c:
            for path in ("/","/api/storage","/api/files","/assets/app.js"):
                self.assertEqual(c.get(path).status_code,401)
            self.assertEqual(c.get("/",auth=("owner","wrong")).status_code,401)
            self.assertEqual(c.get("/",auth=AUTH).status_code,200)
            self.assertEqual(c.post("/api/files?name=bad",content=b"x",auth=AUTH).status_code,403)

    def test_persistence_folder_search_rename_and_bin(self):
        with self.client as c:
            folder=c.post("/api/folders",json={"name":"Project"},auth=AUTH,headers=WRITE).json()["id"]
            result=self.put(c,"Notes.txt",b"actual bytes",parent=folder)
            self.assertEqual(result.status_code,201)
            item=result.json()["id"]
            self.assertEqual((self.root/"objects"/item).read_bytes(),b"actual bytes")
            self.assertEqual(c.patch("/api/files/"+item,json={"name":"Updated.txt"},auth=AUTH,headers=WRITE).status_code,200)
            self.assertEqual(c.get("/api/files?q=updated",auth=AUTH).json()[0]["id"],item)
            self.assertEqual(c.get("/api/files/"+item,auth=AUTH).content,b"actual bytes")
            self.assertEqual(c.delete("/api/files/"+folder,auth=AUTH,headers=WRITE).status_code,200)
            self.assertEqual(c.get("/api/files/"+item,auth=AUTH).status_code,404)
            self.assertEqual(c.get("/api/storage",auth=AUTH).json()["trash"],12)
        with TestClient(create_app(self.root,AUTH[1],quota=1200,limit=800,reserve=0)) as c:
            self.assertEqual(c.get("/api/files?trash=true",auth=AUTH).json()[0]["id"],folder)
            self.assertEqual(c.post(f"/api/trash/{folder}/restore",auth=AUTH,headers=WRITE).status_code,200)
            self.assertEqual(c.get("/api/files/"+item,auth=AUTH).content,b"actual bytes")
            c.delete("/api/files/"+folder,auth=AUTH,headers=WRITE).raise_for_status()
            c.delete("/api/trash/"+folder,auth=AUTH,headers=WRITE).raise_for_status()
            self.assertEqual(c.get("/api/storage",auth=AUTH).json()["used"],0)
            self.assertFalse((self.root/"objects"/item).exists())

    def test_backend_limits_recycle_charged_and_traversal(self):
        with self.client as c:
            for name in ("../elsewhere","..","a/b","a\\b"):
                self.assertEqual(self.put(c,name,b"x").status_code,400)
            self.assertEqual(c.get("/api/files/invalid",auth=AUTH).status_code,404)
            self.assertEqual(self.put(c,"oversize",b"x"*801).status_code,413)
            item=self.put(c,"fits",b"x"*800).json()["id"]
            c.delete("/api/files/"+item,auth=AUTH,headers=WRITE).raise_for_status()
            self.assertEqual(self.put(c,"no-room",b"x"*401).status_code,413)
            self.assertEqual(c.get("/api/storage",auth=AUTH).json()["remaining"],400)

    def test_original_metadata_and_multipart(self):
        token="a"*32
        with closing(sqlite3.connect(self.root/"metadata.sqlite3")) as db, db:
            db.execute("CREATE TABLE files(id TEXT PRIMARY KEY,name TEXT NOT NULL,size INTEGER NOT NULL)")
            db.execute("INSERT INTO files VALUES(?,?,?)",(token,"old.txt",3))
            db.commit()
        (self.root/"objects"/token).write_bytes(b"old")
        with self.client as c:
            self.assertEqual(c.get("/api/files/"+token,auth=AUTH).content,b"old")
            r=c.post("/api/files",files={"file":("new.txt",b"legacy request")},auth=AUTH,headers=WRITE)
            self.assertEqual(r.status_code,201,r.text)

    def test_concurrent_reservation_prevents_quota_overshoot(self):
        async def exercise():
            ready=asyncio.Event()
            proceed=asyncio.Event()
            async def first_body():
                ready.set()
                await proceed.wait()
                yield b"a"*700
            async with self.app.router.lifespan_context(self.app):
                transport=httpx.ASGITransport(app=self.app)
                async with httpx.AsyncClient(transport=transport,base_url="http://test") as c:
                    first=asyncio.create_task(c.post("/api/files?name=first",content=first_body(),auth=AUTH,
                                                   headers={**WRITE,"Content-Length":"700"}))
                    try:
                        await asyncio.wait_for(ready.wait(),2)
                        self.assertEqual((await c.get("/api/storage",auth=AUTH)).json()["reserved"],700)
                        second=await c.post("/api/files?name=second",content=b"b"*700,auth=AUTH,headers=WRITE)
                        self.assertEqual(second.status_code,413)
                    finally:
                        proceed.set()
                        accepted=await first
                    self.assertEqual(accepted.status_code,201)
                    usage=(await c.get("/api/storage",auth=AUTH)).json()
                    self.assertEqual((usage["used"],usage["reserved"]),(700,0))
        asyncio.run(exercise())

    def test_disk_headroom(self):
        app=create_app(self.root,AUTH[1],quota=1200,limit=800,reserve=10**18)
        with TestClient(app) as c:
            self.assertEqual(self.put(c,"not-enough-space",b"x").status_code,507)
