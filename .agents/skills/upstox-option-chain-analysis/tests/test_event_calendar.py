from __future__ import annotations
import unittest
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"services"))
from event_calendar import normalize_event,ingest_feed_payload
from event_sources import parse_rss_items
class DuplicateError(Exception): code=11000
class FakeCollection:
 def __init__(self):self.docs={}
 def insert_one(self,doc):
  if doc["event_id"] in self.docs:raise DuplicateError("duplicate key")
  self.docs[doc["event_id"]]=doc
 def create_index(self,*args,**kwargs):return None
class EventCalendarTests(unittest.TestCase):
 def setUp(self):
  self.event={"title":"RBI Monetary Policy Decision","scheduled_at":"2026-12-10T10:00:00+05:30","source_timestamp":"2026-12-01T12:00:00+05:30","source_url":"https://www.rbi.org.in/example","source_name":"RBI"}
 def test_timezone_required(self):
  with self.assertRaises(ValueError):normalize_event({**self.event,"source_timestamp":"2026-12-01T12:00:00"},feed_url="https://feed.example")
 def test_scheduled_time_required(self):
  with self.assertRaises(ValueError):normalize_event({k:v for k,v in self.event.items() if k!="scheduled_at"},feed_url="https://feed.example")
 def test_duplicate_scheduled_event(self):
  c=FakeCollection();r=ingest_feed_payload([self.event,{**self.event,"source_url":"https://another.example/item"}],feed_url="https://feed.example",collection=c)
  self.assertEqual(r,{"inserted":1,"duplicates":1,"rejected":0})
 def test_breaking_news_keeps_scheduled_null(self):
  item={"event_type":"breaking_news","title":"RBI liquidity update","published_at":"2026-12-05T09:00:00+05:30","source_timestamp":"2026-12-05T09:00:00+05:30","source_url":"https://rbi.org.in/item","source_name":"RBI"}
  event=normalize_event(item,feed_url="https://rbi.org.in/feed.xml")
  self.assertIsNone(event["scheduled_at"]);self.assertEqual(event["published_at"],"2026-12-05T03:30:00+00:00")
 def test_rss_date_normalized(self):
  xml='<rss><channel><item><title>RBI liquidity update</title><link>https://rbi.org.in/item</link><pubDate>Sat, 05 Dec 2026 09:00:00 +0530</pubDate></item></channel></rss>'
  rows=parse_rss_items(xml,source_name="RBI",feed_url="https://rbi.org.in/feed.xml")
  self.assertEqual(rows[0]["published_at"],"2026-12-05T03:30:00+00:00")
 def test_missing_data_rejected(self):
  r=ingest_feed_payload([{"title":"missing"}],feed_url="https://feed.example",collection=FakeCollection());self.assertEqual(r["rejected"],1)
if __name__=="__main__":unittest.main()
