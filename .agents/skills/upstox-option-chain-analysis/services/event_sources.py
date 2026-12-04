"""Read-only adapters for official RSS, Upstox News and GDELT."""
from __future__ import annotations
from datetime import datetime,timezone
from email.utils import parsedate_to_datetime
import json,os,re,xml.etree.ElementTree as ET
from typing import Any
from urllib.parse import urlparse
import requests
from event_calendar import ensure_event_indexes,normalize_event,ingest_feed_payload
TIMEOUT=20
UA="AlgoAppV2-MarketEvents/1.0"
DEFAULT_RSS=(
 {"name":"RBI_PRESS_RELEASES","url":"https://www.rbi.org.in/pressreleases_rss.xml","country":"IN","category":"CENTRAL_BANK"},\n {"name":"RBI_NOTIFICATIONS","url":"https://www.rbi.org.in/notifications_rss.xml","country":"IN","category":"CENTRAL_BANK"},
 {"name":"SEBI","url":"https://www.sebi.gov.in/sebirss.xml","country":"IN","category":"REGULATORY"})
def _time(value:Any)->str|None:
 if value is None:return None
 text=str(value).strip()
 try:dt=datetime.fromisoformat(text.replace("Z","+00:00"))
 except ValueError:
  try:dt=parsedate_to_datetime(text)
  except (TypeError,ValueError,OverflowError):
   if not re.fullmatch(r"\d{14}",text):return None
   try:dt=datetime.strptime(text,"%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)
   except ValueError:return None
 if dt.tzinfo is None:return None
 return dt.astimezone(timezone.utc).isoformat()
def _field(item:ET.Element,names:set[str])->str|None:
 for node in item.iter():
  if node.tag.rsplit("}",1)[-1].lower() in names and node.text and node.text.strip():return node.text.strip()
 return None
def parse_rss_items(xml_text:str,*,source_name:str,feed_url:str,country:str|None=None,category:str="MARKET_NEWS")->list[dict[str,Any]]:
 root=ET.fromstring(xml_text);out=[]
 for item in root.iter():
  if item.tag.rsplit("}",1)[-1].lower() not in {"item","entry"}:continue
  title=_field(item,{"title"});link=_field(item,{"link","guid","id"})
  if not link:
   for node in item:
    if node.tag.rsplit("}",1)[-1].lower()=="link" and node.attrib.get("href"):link=node.attrib["href"];break
  published=_time(_field(item,{"pubdate","published","updated","date"}))
  if not title or not link or not published:continue
  out.append({"event_type":"breaking_news","title":title,"summary":_field(item,{"description","summary","content"}),
   "published_at":published,"source_timestamp":published,"source_url":link,"source_name":source_name,
   "country":country,"category":category,"status":"published","verification_state":"source_attributed"})
 return out
def _store(items:list[dict[str,Any]],url:str,collection:Any)->dict[str,int]:
 counts={"inserted":0,"duplicates":0,"rejected":0}
 for item in items:
  try:collection.insert_one(normalize_event(item,feed_url=url));counts["inserted"]+=1
  except Exception as exc:
   if getattr(exc,"code",None)==11000 or "duplicate" in str(exc).lower():counts["duplicates"]+=1
   elif isinstance(exc,(TypeError,ValueError)):counts["rejected"]+=1
   else:raise
 return counts
def _array_env(name:str)->list[Any]:
 raw=os.getenv(name,"").strip()
 if not raw:return []
 value=json.loads(raw)
 if not isinstance(value,list):raise ValueError(f"{name} must be a JSON array")
 return value
def _rss(feed:dict[str,Any],collection:Any)->dict[str,Any]:
 url=str(feed.get("url") or "").strip()
 if urlparse(url).scheme!="https":raise ValueError("RSS feed URL must use HTTPS")
 r=requests.get(url,headers={"Accept":"application/rss+xml, application/atom+xml, application/xml","User-Agent":UA},timeout=TIMEOUT);r.raise_for_status()
 name=str(feed.get("name") or "RSS")
 items=parse_rss_items(r.text,source_name=name,feed_url=url,country=feed.get("country"),category=str(feed.get("category") or "MARKET_NEWS"))
 return {"provider":name,**_store(items,url,collection),"fetched":len(items)}
def _upstox(keys:list[str],token:str,collection:Any)->dict[str,Any]:
 out={"provider":"UPSTOX","inserted":0,"duplicates":0,"rejected":0,"fetched":0}
 for i in range(0,len(keys),30):
  batch=keys[i:i+30]
  r=requests.get("https://api.upstox.com/v2/news",params={"category":"instrument_keys","instrument_keys":",".join(batch),"page_number":1,"page_size":100},
   headers={"Accept":"application/json","Authorization":f"Bearer {token}","User-Agent":UA},timeout=TIMEOUT);r.raise_for_status()
  payload=r.json()
  if payload.get("status")!="success":raise RuntimeError(f"Upstox News API status={payload.get('status')!r}")
  for instrument,articles in (payload.get("data") or {}).items():
   for article in articles if isinstance(articles,list) else []:
    try:published=datetime.fromtimestamp(float(article["published_time"])/1000,timezone.utc).isoformat()
    except (KeyError,TypeError,ValueError,OSError,OverflowError):out["rejected"]+=1;continue
    item={"event_type":"breaking_news","title":article.get("heading"),"summary":article.get("summary"),"published_at":published,
     "source_timestamp":published,"source_url":article.get("article_link"),"source_name":"UPSTOX","category":"INSTRUMENT_NEWS",
     "country":"IN","affected_instruments":[instrument],"status":"published"}
    counts=_store([item],"https://api.upstox.com/v2/news",collection)
    for k in ("inserted","duplicates","rejected"):out[k]+=counts[k]
    out["fetched"]+=1
 return out
def _gdelt(queries:list[str],collection:Any)->dict[str,Any]:
 out={"provider":"GDELT","inserted":0,"duplicates":0,"rejected":0,"fetched":0};endpoint="https://api.gdeltproject.org/api/v2/doc/doc"
 for query in queries:
  r=requests.get(endpoint,params={"query":query,"mode":"ArtList","format":"json","maxrecords":50,"timespan":"24h","sort":"DateDesc"},
   headers={"Accept":"application/json","User-Agent":UA},timeout=TIMEOUT);r.raise_for_status()
  for article in r.json().get("articles",[]):
   published=_time(article.get("seendate") or article.get("datetime"))
   if not published:out["rejected"]+=1;continue
   item={"event_type":"breaking_news","title":article.get("title"),"published_at":published,"source_timestamp":published,
    "source_url":article.get("url"),"source_name":"GDELT","category":"GLOBAL_MARKET_NEWS","country":article.get("sourcecountry")}
   counts=_store([item],endpoint,collection)
   for k in ("inserted","duplicates","rejected"):out[k]+=counts[k]
   out["fetched"]+=1
 return out
def ingest_market_event_sources(collection:Any,*,upstox_token:str|None=None)->dict[str,Any]:
 ensure_event_indexes(collection);providers=[];errors=[]
 def run(name:str,fn:Any)->None:
  try:providers.append(fn())
  except Exception as exc:errors.append({"provider":name,"error":str(exc)})
 for feed in list(DEFAULT_RSS)+_array_env("MARKET_EVENT_RSS_FEEDS_JSON"):
  run(str(feed.get("name") or "RSS"),lambda feed=feed:_rss(feed,collection))
 for feed in _array_env("MARKET_EVENT_FEEDS_JSON"):
  name=str(feed.get("name") or "JSON_FEED") if isinstance(feed,dict) else "JSON_FEED"
  def fetch_json(feed:Any=feed,name:str=name)->dict[str,Any]:
   if not isinstance(feed,dict):raise ValueError("feed must be an object")
   url=str(feed.get("url") or "")
   if urlparse(url).scheme!="https":raise ValueError("JSON feed URL must use HTTPS")
   r=requests.get(url,headers={"Accept":"application/json","User-Agent":UA},timeout=TIMEOUT);r.raise_for_status()
   counts=ingest_feed_payload(r.json(),feed_url=url,collection=collection)
   return {"provider":name,**counts,"fetched":sum(counts.values())}
  run(name,fetch_json)
 keys=[x.strip() for x in os.getenv("MARKET_EVENT_INSTRUMENT_KEYS","").split(",") if x.strip()]
 if keys and upstox_token:run("UPSTOX",lambda:_upstox(keys,upstox_token,collection))
 elif keys:errors.append({"provider":"UPSTOX","error":"Skipped: no access token available"})
 try:
  queries=[str(x).strip() for x in _array_env("MARKET_EVENT_GDELT_QUERIES_JSON") if str(x).strip()]
  if queries:run("GDELT",lambda:_gdelt(queries,collection))
 except Exception as exc:errors.append({"provider":"GDELT","error":str(exc)})
 totals={k:sum(int(p.get(k,0)) for p in providers) for k in ("inserted","duplicates","rejected","fetched")}
 return {"providers":providers,"errors":errors,**totals}
