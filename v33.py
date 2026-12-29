#!/usr/bin/env python3
"""BookScout 2.x / 3.x -> 3.3 in-place upgrade. Does not read or replace credentials."""
import fcntl
import hashlib
import os
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT=Path("/opt/bookscout")
UNIT=Path("/etc/systemd/system/bookscout.service")
READY=Path("/run/bookscout/ready")
LOCK="/run/bookscout-install.lock"
OLD={'bot.py': ['3ac8c631011d550ea3afecd3be5b9bd74abe502b76dbd57ed132afcbbe4ce4c2', '3c95fb755a3ad66458958d0cdb84a83bc3b14e9275ba3cfbd3105aa03ffa60ca', '3d5acc78cdcb88da9430c537fb9cbf0e52025c3b431dfaf8281e568f782c6748', '49b65d9623e45e0454fa9847e2be174ebdd9098a92cc6b2f007340660772193e', '9b5d7d5c7e82e2eb4487ebdcb576b8e6041d290ddd97476b6feb09fa1c734f30', 'cc9d30f36323b24d4f6cfc0f44b42cbbd173bdb653568a20d109e4db206200c7'], 'sources.py': ['017df937aa3c007000fac982ab71a065b2d45b819cb7db40eded152e5a99d191', '8a8fa7b73929b7cb0e766a397eacb215637f8112731e4b59c1d4fe2581a1544f', '9532ffaac0e756129d2aa080aaadf7c8e7903da481eadd16fdc447969833773b', 'ad92d59e31281645313488ad1e18b3f99d668b722e8ab5787bf8b30cecbc070b', 'ae8b6eb7d59f8e645259e0759d7adfc32a86604e65c49a478f101d52c9afeae3', 'cabd4668c065c947f2929153fcff231957a46485eef1f134727a20cb14be6c82'], 'downloads.py': ['06daf0872f5aa65dae4265e07ed7f68f8e46e2d7a1faa0ed7ed0c093711b644e', '0eeb813060b6086f734aa96e66a458ecace19cfff1838cfeeea63289824b3dfb', '725e290ddd654aa0ed7878869e4bb3b152f076a3fb2f7577e3e6a1134806d931', '7f878a3e1b7821d90d50ae9568b8c7ca830419a0cc8c8f00551f31dcdf3225bc', 'c63b38b9df332351a41fc1af10ce833c80868ab444b49aeebbb1562113574fd0', 'ed9d5bdc91bd69cb2412e07cdcf60009c5d927035284a11dbc8e7613210c1ce4'], 'launch.py': ['64d8c1ec180dea954e4ff0672abbe99889f60a13f3c715133cae9e8924a4a8d3'], 'requirements.txt': ['c85a5e1a69fa026d591a5f1aa9a1b617eebd345fa1ca30750172e0bffbd69c8d'], 'bookscout.service': ['3c46af32c8b0736f33f8791f6052bb21c498740256bf70c4bb6c7c82062b66dd']}
FILES={
'sources.py':r'''"""只读取公开的书目和引文，不处理文件下载、登录或人机验证。"""
import asyncio
import json
import re
import time
import unicodedata
from dataclasses import dataclass
from difflib import SequenceMatcher
from urllib.parse import urljoin, urlparse, quote, urlencode

import httpx
from lxml import html

Z, W, L, S, A, O, C = ("Z-Library", "WeLib", "LibGen", "Sci-Hub",
                       "Internet Archive", "Open Library", "Crossref")
HOME = {Z:"https://z-library.sk", W:"https://zh.welib.gl", L:"https://libgen.li",
        S:"https://sci-hub.ru", A:"https://archive.org", O:"https://openlibrary.org",
        C:"https://api.crossref.org"}
G, I, V = "Google 图书", "Apple Books", "中文维基文库"
HOME.update({G:"https://books.google.com", I:"https://books.apple.com", V:"https://zh.wikisource.org"})
SLUM = "https://open-slum.org/"
DOI = re.compile(r"10\.\d{4,9}/[^\s?#]+", re.I)
UA = "BookScoutBot/3.3 (personal bibliographic search)"
LIMIT = 3_000_000

@dataclass(frozen=True)
class Book:
    title: str
    author: str = ""
    year: str = ""
    url: str = ""
    doi: str = ""
    public_files: tuple = ()

@dataclass
class Reply:
    items: list
    status: str

class Stop(Exception):
    pass

def clean(x):
    if isinstance(x, list):
        x = "、".join(clean(i) for i in x[:3])
    return " ".join(str(x or "").split())

FOLD=str.maketrans({"圍":"围","錢":"钱","鍾":"钟","锺":"钟","鐘":"钟","書":"书","記":"记","魯":"鲁",
    "傳":"传","夢":"梦","紅":"红","樓":"楼","體":"体","與":"与","國":"国","曆":"历","歷":"历","時":"时",
    "愛":"爱","經":"经","還":"还","歲":"岁","長":"长","學":"学","貓":"猫","無":"无","戰":"战","爭":"争",
    "說":"说","華":"华","吶":"呐","論":"论","萬":"万","燈":"灯","風":"风","雲":"云","實":"实","著":"着","義":"义","遊":"游","滸":"浒","馬":"马","遷":"迁","異":"异","齋":"斋","孫":"孙","見":"见",
    "羅":"罗","貫":"贯","將":"将","後":"后","龍":"龙","賈":"贾","慶":"庆","聲":"声","詩":"诗","現":"现","塵":"尘","燒":"烧",
    "陰":"阴","陽":"阳","劉":"刘","餘":"余","楊":"杨","臺":"台","兒":"儿","銘":"铭","張":"张","藍":"蓝","廣":"广","陳":"陈",
    "東":"东","漢":"汉","劍":"剑","數":"数","簡":"简","歡":"欢","親":"亲","傷":"伤","書":"书","萬":"万","慮":"虑","殺":"杀"})

TRAD=str.maketrans({s:chr(t) for t,s in FOLD.items() if chr(t) not in "锺著餘"})
def key(x):
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", clean(x)).casefold().translate(FOLD))

def year(x):
    m = re.search(r"\b(?:1[0-9]{3}|20[0-9]{2})\b", clean(x))
    return m[0] if m else ""

def as_doi(q):
    d = re.sub(r"^https?://(?:dx\.)?doi\.org/|^doi:\s*", "", q, flags=re.I)
    return d if DOI.fullmatch(d) else ""

def score(q, title):
    a, b = key(q), key(title)[:350]
    if not a or not b:
        return 0
    if a == b:
        return 1
    # Handle title cards with an edition label or a trailing format indicator.
    title_core=re.sub(r"(?i)\s*[（(\[【]?\s*(?:epub|pdf|txt)\s*[）)\]】]?\s*$","",clean(title))
    if key(title_core)==a:
        return .99
    if key(re.split(r"[（(]",title_core,1)[0])==a and re.search(r"周年纪念版[）)]$",title_core):
        return .95
    if re.search(r'[\u3400-\u9fff]',a):
        if b.startswith(a) and re.fullmatch(
                r"(?:增订版|第[一二三四五六七八九十0-9]+版|修订版|定本|精装版?|珍藏版|新版|典藏版|完整版|全本|简体版?|繁体版?|纪念版|平装版?|插图版|全[0-9一二三四五六七八九十]+册)+",b[len(a):]):
            return .95
        return 0
    if re.search(r"\b(study guide|summary|analysis|review|criticism|workbook)\b",title,re.I):
        return 0
    if len(a)>=4 and key(re.split(r"\s*[:：—(（\[]|\s+-\s+",title,1)[0])==a:
        return .9
    return 0

def author_ok(want,actual):
    return not want or (bool(key(want)) and key(want) in key(actual))

def split_query(text):
    m=re.fullmatch(r"《([^》]+)》\s*(?:[|｜]\s*)?(.*)",text)
    if m:
        return clean(m[1]),clean(m[2])
    parts=re.split("[|｜]",text,1)
    return clean(parts[0]), clean(parts[1]) if len(parts)>1 else ""

def search_url(name, q):
    base = HOME[name]
    if name == Z:
        return base + "/s/" + quote(q, safe="")
    if name == W:
        return base + "/search?" + urlencode({"q":q})
    if name == L:
        return base + "/index.php?" + urlencode({"req":q, "columns[]":"t", "res":25})
    if name == S:
        return base + "/" + quote(as_doi(q), safe="/")
    if name == A:
        return base + "/search?" + urlencode({"query":'mediatype:texts AND title:"'+q.replace('"',' ')+'"'})
    if name == O:
        return base + "/search?" + urlencode({"title":q})
    return "https://search.crossref.org/?" + urlencode({"q":q})

async def read(client, url, params=None):
    """Only follow HTTPS redirects within the same host. Never read PDF payloads."""
    host = urlparse(url).hostname
    for _ in range(4):
        async with client.stream("GET",url,params=params,follow_redirects=False,
                                 timeout=13 if host==urlparse(HOME[L]).hostname else 7) as r:
            if r.is_redirect:
                url = urljoin(str(r.url), r.headers.get("location",""))
                params = None
                loc = urlparse(url)
                if loc.scheme!="https" or loc.hostname!=host or loc.username or loc.port not in (None,443):
                    raise Stop("跨站跳转，已停止")
                if re.search(r"captcha|challenge|/login\b|/signin\b",loc.path,re.I):
                    raise Stop("需验证或登录")
                continue
            if r.status_code in (401,403,429,451):
                raise Stop(f"访问受限 {r.status_code}")
            if r.status_code != 200:
                raise Stop(f"HTTP {r.status_code}")
            mime = r.headers.get("content-type","").lower()
            if mime and not any(x in mime for x in ("text/","json","xhtml")):
                raise Stop("非书目网页")
            data = bytearray()
            async for chunk in r.aiter_bytes():
                data.extend(chunk)
                if len(data)>LIMIT:
                    raise Stop("页面过大")
            return data.decode("utf-8-sig",errors="replace")
    raise Stop("多次跳转")

def page(text):
    if not text.strip():
        raise Stop("响应为空")
    root = html.fromstring(text, parser=html.HTMLParser(no_network=True))
    for node in root.xpath("//style|//script|//noscript|//template"):
        node.drop_tree()
    visible = clean(root.text_content())[:2500].lower()
    if any(t in visible for t in ("verify you are human","verify that you are human",
            "验证您是人类","验证你是人类","security verification","checking your browser",
            "just a moment...", "ddos-guard","attention required!","access denied",
            "checking if the site connection is secure","robot check","are you a robot",
            "enable javascript and cookies","diamwall")) or root.xpath(
                '//*[@id="challenge-running" or @id="challenge-form" or @id="captcha-form"]'):
        raise Stop("需验证或受限")
    return root

def first(node, path):
    for value in node.xpath(path):
        v = clean(value if isinstance(value,str) else value.text_content())
        if v:
            return v
    return ""

def detail(site, path):
    u = urljoin(HOME[site], path or "")
    p = urlparse(u)
    return u if p.netloc==urlparse(HOME[site]).netloc and p.scheme=="https" and not re.search(r'[\s\\]',u) else ""

def parse_books(site, text):
    root = page(text)
    books = []
    if site == Z:
        for card in root.xpath('//z-bookcard|//div[contains(@class,"book-item") and not(.//z-bookcard)]|//div[contains(@class,"resItemBox") and not(.//z-bookcard)]'):
            t = first(card,'.//*[@slot="title"]|.//h3/a|.//a[contains(@href,"/book/")]/@title') or card.get("title")
            a = first(card,'.//*[@slot="author"]|.//*[contains(@class,"authors")]')
            link = card.get("href") or first(card,'.//a[contains(@href,"/book/")]/@href')
            books.append(Book(clean(t),a,year(card.get("year") or first(card,'.//*[contains(@class,"year")]')),detail(site,link)))
    elif site == W:
        for link in root.xpath('//a[contains(@href,"/md5/") or contains(@href,"/book/")]'):
            title = first(link,'.//h2|.//h3|.//h4|.//*[contains(@class,"title")]|.//img/@alt') or clean(link.get("title") or link.text_content())
            if not title or title.lower() in ("download","下载","详情","查看"):
                continue
            author = first(link,'../a[contains(@href,"author")]|../descendant::*[contains(@class,"author")]|../following-sibling::*[1]/a[contains(@href,"author")]')
            books.append(Book(title,author,"",detail(site,link.get("href"))))
    elif site == L:
        for row in root.xpath('//tr[td]'):
            cells = row.xpath("./td")
            for i, cell in enumerate(cells):
                links = cell.xpath('.//a[contains(@href,"edition.php") or contains(@href,"/edition/") or contains(@href,"book/index.php") or contains(@href,"fiction/") or contains(@href,"ads.php") or contains(@href,"file.php") or contains(@href,"/book/")]')
                links = [a for a in links if clean(a.text_content()) and not re.fullmatch(r'[\[\]\s\d]+',clean(a.text_content()))]
                if not links:
                    continue
                title = clean(links[0].text_content())
                author = first(row,'.//a[contains(@href,"author")]')
                if not author and len(cells)>i+1:
                    idx = i+1 if i==0 or clean(cells[i-1].text_content()).isdigit() else i-1
                    author = clean(cells[idx].text_content())
                mirrors=tuple(("detail",detail(site,u)) for u in row.xpath('.//a[contains(@href,"ads.php")]/@href')[:2])
                books.append(Book(title,author,year(" ".join(c.text_content() for c in cells[i+1:])),
                                  detail(site,links[0].get("href")),public_files=mirrors))
                break
    if not books:
        if re.search(r'no (?:books|results|records) found|0 records found|未找到结果|没有找到相关', clean(root.text_content()), re.I):
            return []
        raise Stop("页面未识别")
    return [b for b in books if b.title]

def parse_sci(text, doi):
    root = page(text)
    meta = {m.get("name","").lower():m.get("content","") for m in root.xpath('//meta[@name][@content]')}
    actual = meta.get("citation_doi","")
    if actual and actual.casefold()!=doi.casefold():
        raise Stop("DOI 不匹配")
    title = meta.get("citation_title") or first(root,'//*[@id="citation"]//i|//*[@id="citation"]//em|//*[@id="citation"]')
    if not clean(title):
        raise Stop("未核实引文")
    return [Book(clean(title),clean(meta.get("citation_author")),year(meta.get("citation_date")),
                 "https://doi.org/"+quote(doi,safe="/"),doi)]

async def catalog(client, name, q):
    if name == A:
        term = re.sub(r'["\\]+'," ",q)
        p = {"q":'mediatype:texts AND title:"'+term+'"',"output":"json","rows":12,
             "fl[]":["identifier","title","creator","year","date"]}
        data = json.loads(await read(client,HOME[A]+"/advancedsearch.php",p))
        return [Book(clean(d.get("title")),clean(d.get("creator")),year(d.get("year") or d.get("date")),
                     HOME[A]+"/details/"+quote(d["identifier"],safe="")) for d in data["response"]["docs"] if d.get("identifier")]
    if name == O:
        p = {"title":q,"limit":10,"fields":"key,title,author_name,first_publish_year"}
        data = json.loads(await read(client,HOME[O]+"/search.json",p))
        return [Book(clean(d.get("title")),clean(d.get("author_name")),year(d.get("first_publish_year")),
                     detail(O,d.get("key"))) for d in data["docs"]]
    if name == G:
        params={"q":"intitle:"+q,"maxResults":15,"printType":"books"}
        data=json.loads(await read(client,"https://www.googleapis.com/books/v1/volumes",params))
        out=[]
        for item in data.get("items",[]):
            vid=clean(item.get("id"))
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}",vid):
                continue
            v=item.get("volumeInfo") or {}
            access=item.get("accessInfo") or {}
            links=[]
            if access.get("publicDomain") is True and access.get("accessViewStatus")=="FULL_PUBLIC_DOMAIN":
                for fmt in ("epub","pdf"):
                    doc=access.get(fmt) or {}
                    if doc.get("isAvailable") is True and doc.get("downloadLink"):
                        links.append((fmt,clean(doc["downloadLink"])))
            out.append(Book(clean(v.get("title")),clean(v.get("authors")),year(v.get("publishedDate")),
                            HOME[G]+"/books?id="+vid,public_files=tuple(links)))
        return out
    if name == I:
        params={"term":q,"media":"ebook","entity":"ebook","limit":15,"country":"us"}
        data=json.loads(await read(client,"https://itunes.apple.com/search",params))
        return [Book(clean(d.get("trackName")),clean(d.get("artistName")),year(d.get("releaseDate")),
                     HOME[I]+"/us/book/id"+str(d["trackId"])) for d in data["results"] if type(d.get("trackId"))==int]
    if name == V:
        params={"action":"query","titles":q,"redirects":1,"converttitles":1,"format":"json","formatversion":2,"prop":"pageprops"}
        data=json.loads(await read(client,HOME[V]+"/w/api.php",params))
        return [Book(clean(d["title"]),url=HOME[V]+"/wiki/"+quote(d["title"],safe=""))
                for d in data["query"]["pages"] if d.get("ns")==0 and "missing" not in d and "invalid" not in d
                and "disambiguation" not in d.get("pageprops",{})]
    if name == C:
        doi = as_doi(q)
        u = HOME[C]+"/works"
        p = {"query.title":q, "rows":5}
        if doi:
            u += "/"+quote(doi,safe="/")
            p = None
        data = json.loads(await read(client,u,p))["message"]
        entries = [data] if doi else data["items"]
        out = []
        for d in entries:
            code = as_doi(d.get("DOI",""))
            if not code:
                continue
            author = "、".join(clean(a.get("name") or (a.get("given","")+" "+a.get("family",""))) for a in d.get("author",[])[:2])
            date = d.get("published",{}).get("date-parts",[[]])[0]
            out.append(Book(clean(d.get("title")),author,year(date),"https://doi.org/"+quote(code,safe="/"),code))
        return out
    text = await read(client,search_url(name,q))
    return parse_sci(text,q) if name==S else parse_books(name,text)

async def guard(job, timeout=8):
    try:
        return await asyncio.wait_for(job, timeout)
    except Stop as e:
        return str(e)
    except (asyncio.TimeoutError,httpx.TimeoutException):
        return "超时"
    except httpx.ConnectError as exc:
        why=str(exc).lower()
        if "certificate" in why or "ssl" in why:
            return "TLS 连接失败"
        if "name resolution" in why or "name or service" in why or "getaddrinfo" in why:
            return "域名解析失败"
        return "连接失败"
    except httpx.HTTPError:
        return "网络异常"
    except Exception:
        return "响应格式异常"

async def lookup(client, name, query, author="", timeout=8):
    found = await guard(catalog(client,name,query),timeout)
    if isinstance(found,str):
        return Reply([],found)
    if not found:
        return Reply([],"未检出")
    direct = as_doi(query)
    best, seen = [], set()
    def rank(b):
        if name==C:
            return SequenceMatcher(None,key(query),key(b.title)[:350]).ratio()
        return score(query,b.title)
    for b in sorted(found,key=rank,reverse=True):
        k = (key(b.title),key(b.author),b.year,b.doi.casefold())
        if not k[0] or k in seen:
            continue
        if not author_ok(author,b.author) or (not direct and rank(b)<.70):
            continue
        seen.add(k)
        best.append(b)
        if len(best)==3:
            break
    return Reply(best,f"匹配 {len(best)} 条" if best else "无高相关结果")

def parse_monitor(text):
    root = page(text)
    t = clean(" ".join(root.itertext()))
    values = {}
    for name in (Z,W,L,S,A):
        host = urlparse(HOME[name]).hostname
        m = re.search(r"(?<![\w.-])"+re.escape(host)+r"\s+(UP|DOWN|DEGRADED|PROTECTED|UNKNOWN|COLLECTING)\b", t,re.I)
        if m:
            values[name]=m[1].upper()
    if not values:
        raise Stop("监测页未识别")
    stamp = re.search(r"Generated at\s+(\d{4}-\d\d-\d\d)T(\d\d:\d\d)",t)
    return values, (" ".join(stamp.groups())+" UTC" if stamp else "时间未标注")

class Engine:
    def __init__(self, client):
        self.client=client
        self.cached=None
        self.until=0
        self.last={}
        self.cooldown={}

    async def books(self,q,author=""):
        names=[A,O,G,I,Z,W,L]
        if re.search(r"[\u3400-\u9fff]",q) and not author:
            names.append(V)
        async def one(n):
            until,reason=self.cooldown.get(n,(0,""))
            if time.monotonic()<until:
                return Reply([],reason+"（稍后重试）")
            result=await lookup(self.client,n,q,author,13 if n==L else 6)
            if result.status.startswith(("需验证","访问受限","超时","域名解析失败","TLS 连接失败","连接失败")):
                self.cooldown[n]=(time.monotonic()+120,result.status)
            return result
        values=await asyncio.gather(*(one(n) for n in names))
        self.last={n:r.status for n,r in zip(names,values)}
        return dict(zip(names,values))

    async def monitor(self):
        if time.monotonic()>=self.until:
            async def fetch():
                return parse_monitor(await read(self.client,SLUM))
            self.cached=await guard(fetch(),5)
            self.until=time.monotonic()+(45 if isinstance(self.cached,str) else 300)
        return self.cached

    async def search(self,q,paper=False):
        doi = as_doi(q)
        cross = asyncio.create_task(lookup(self.client,C,q))
        async def sci():
            code = doi
            if not code:
                reply = await cross
                candidates = {b.doi for b in reply.items if key(b.title)==key(q)}
                if len(candidates)!=1:
                    return Reply([],"缺少唯一 DOI")
                code = candidates.pop()
            return await lookup(self.client,S,code)
        names = [] if doi or paper else [Z,W,L,A,O]
        if paper:
            replies=await asyncio.gather(cross,sci())
            self.last={n:r.status for n,r in zip((C,S),replies)}
            return dict(zip((C,S),replies)),None
        tasks = [lookup(self.client,n,q) for n in names]+[cross,sci(),self.monitor()]
        *results, status = await asyncio.gather(*tasks)
        return dict(zip(names+[C,S],results)),status


    async def probes(self):
        async def one(n):
            text=await read(self.client,HOME[n]+"/")
            root=page(text)
            if not first(root,"//title|//h1"):
                raise Stop("空白或动态页")
            return "首页有响应"
        *states,m=await asyncio.gather(*(guard(one(n),6) for n in (Z,W,L,S,A)),self.monitor())
        return dict(zip((Z,W,L,S,A),states)),m

''',
'downloads.py':r'''"""只交付所选版本。下载地址由受信目录构造，按钮内只有随机编号。"""
import asyncio
import hashlib
import json
import re
import secrets
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote, urljoin, urlsplit

import httpx
from sources import TRAD,A, G, Z, W, L, HOME, page, author_ok, as_doi, clean, key, read, score, Stop, guard

MAX_BYTES = 49_000_000
SHELF = Path(__file__).resolve().parent / "shelf"
FORMATS = {"epub":"application/epub+zip", "pdf":"application/pdf", "txt":"text/plain"}
MIRRORS = ("https://mirrors.xmission.com/gutenberg/cache/epub/",
           "https://www.ibiblio.org/pub/docs/books/gutenberg/cache/epub/")
@dataclass(frozen=True)
class File:
    title: str
    source: str
    fmt: str
    where: str
    page: str=""
    author: str=""
    size: int=0
    license: str=""
    repo: str=""
    oid: str=""
    branch: str=""
    prefix: str=""

    @property
    def filename(self):
        t=re.sub(r'[\x00-\x1f\\/:*?"<>|\u202a-\u202e\u2066-\u2069]',"_",self.title)
        return (t.strip(" .")[:52] or "Book")+"."+self.fmt


# Public catalog roots only. Branch listings supply every path, size and object ID.
REPOS={
    "tuian/Books-2": "master",
    "0voice/expert_readed_books": "master",
    "censek/My-bookshelves": "master",
    "fancy88/iBook": "master",
    "jugetaozi/ibooks": "master",
    "hankinghu/literature-books": "master",
    "suiran17/Book-1": "main",
    "Mrhuangyi/Ebooks-Shared": "master",
    "holyshell/Books": "master",
    "NicholasBxt/FreeBook--": "master",
    "coderBi/book": "master",
    "mahavivo/core-books": "main",
    "BlankRain/ebooks": "master",
    "zbutfly/liblio": "master"
}
GH="GitHub"
GIT_API="https://api.github.com/repos/"
GIT_RAW="https://raw.githubusercontent.com/"
OID=re.compile("[a-f0-9]{40}")
MARKS=re.compile(r"^(?:\s*(?:【(?:精|精校|精校版|完结|精品|推荐)】|[A-Za-z]?\d{2,6}[_、. -]+|[\[【](?:PDF|TXT|EPUB)[\]】]))+",re.I)
DIVIDE=re.compile(r"(?:\s*[-_—|:：]+\s*|\s+|[()（）《》【】\[\]]+)")
EDITION=re.compile(r"^(?:全集|全本|上下册|上下卷|全套|完整版|未删减版|[简繁]体版?|插图版|精校版?|珍藏版|精装版?|全[0-9一二三四五六七八九十两]+[部册卷]|修订版|典藏版|中文版|中文高清版|第[0-9一二三四五六七八九十]+版|新版|增订版|纪念版)+$")
STUDY=re.compile(r"修辞|分析|解读|论文|研究|导读|述评|读后感|读书笔记|书评|评析|试读|样章|电子书目录|答案解析|\.exe",re.I)

def path_ok(p):
    return (isinstance(p,str) and 0<len(p)<=420 and not re.search(r"[\x00-\x1f\\\u202a-\u202e\u2066-\u2069]",p)
            and not any(part in ("",".","..") for part in p.split("/")))

def tree_entries(data):
    rows=[]
    for obj in data["tree"]:
        p=obj.get("path")
        n=obj.get("size")
        digest=obj.get("sha","")
        if (obj.get("type")!="blob" or obj.get("mode") not in ("100644","100755")
            or not path_ok(p) or not OID.fullmatch(digest) or type(n)!=int or not 1024<=n<=MAX_BYTES):
            continue
        stem,dot,fmt=p.rsplit("/",1)[-1].rpartition(".")
        if not dot or not stem or fmt.lower() not in FORMATS:
            continue
        stem=clean(stem)
        rows.append((key(stem),stem,p,fmt.lower(),n,digest))
    return rows

def rank_name(q,author,stem):
    """Require a whole title component. Only short author or edition fields may surround it."""
    import unicodedata
    original=unicodedata.normalize("NFKC",stem)
    name=MARKS.sub("",original).strip()
    if re.match(r"^\d{1,3}_\d{1,3}_",original):
        name=re.sub(r"^\d{1,3}_\d{1,3}_","",original).strip()
    name=re.sub(r"(?i)[_\s-]+TXT小说天堂$","",name)
    if key(original)==q:
        name=original
    def title_score(part):
        k=key(part)
        if k==q:
            return 100
        if k.startswith(q) and EDITION.fullmatch(k[len(q):]):
            return 90
        return 0
    rank=title_score(name)
    if rank:
        return 0 if author else rank
    parts=[j for j in DIVIDE.split(name) if j]
    pairs=[]
    if len(parts)>1:
        for i in range(1,min(8,len(parts))):
            pairs.append(("".join(parts[:i]),"".join(parts[i:])))
            pairs.append(("".join(parts[i:]),"".join(parts[:i])))
    bracket=re.search(r"《([^》]+)》",name)
    if bracket:
        pairs.append((bracket[1],name[:bracket.start()]+name[bracket.end():]))
    best=0
    for title,extra in pairs:
        r=title_score(title)
        if not r or STUDY.search(extra):
            continue
        who=re.sub(r"^(?:作者|著者|文)[:：]?","",key(extra)).removesuffix("着")
        if author:
            if who==author or (who.startswith(author) and EDITION.fullmatch(who[len(author):])):
                best=max(best,r+15)
        elif (not who or EDITION.fullmatch(who) or re.fullmatch(r"[\u3400-\u9fff]{2,6}",who)
              or re.fullmatch(r"[a-z]{4,35}",who)):
            best=max(best,r-2 if len(who)<=4 else r-6)
    return best

async def load_tree(client,repo):
    u=GIT_API+repo+"/git/trees/HEAD"
    async with client.stream("GET",u,params={"recursive":"1"},follow_redirects=False,timeout=7) as r:
        if r.status_code in (403,429) and r.headers.get("x-ratelimit-remaining")=="0":
            raise Stop("API 额度已用完")
        if r.status_code!=200:
            raise Stop("HTTP "+str(r.status_code))
        buf=bytearray()
        async for block in r.aiter_bytes(65536):
            buf.extend(block)
            if len(buf)>8_000_000:
                raise Stop("目录过大")
        data=json.loads(buf)
        return tree_entries(data),bool(data.get("truncated"))

import sqlite3

class Library:
    """Only public catalogue metadata belongs here. Never store credentials or message logs."""
    def __init__(self,path):
        self.db=sqlite3.connect(path,timeout=2)
        self.db.executescript("""
        PRAGMA foreign_keys=ON;
        PRAGMA temp_store=MEMORY;
        CREATE TABLE IF NOT EXISTS libraries(
            repo TEXT COLLATE NOCASE PRIMARY KEY,branch TEXT NOT NULL,added INTEGER NOT NULL,
            checked INTEGER NOT NULL,due INTEGER NOT NULL,error TEXT NOT NULL,builtin INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS books(
            repo TEXT COLLATE NOCASE NOT NULL REFERENCES libraries(repo) ON DELETE CASCADE,
            name TEXT NOT NULL,stem TEXT NOT NULL,path TEXT NOT NULL,fmt TEXT NOT NULL,
            size INTEGER NOT NULL,oid TEXT NOT NULL,PRIMARY KEY(repo,path)) WITHOUT ROWID;
        CREATE INDEX IF NOT EXISTS book_blob ON books(oid);
        CREATE TABLE IF NOT EXISTS links(
            url TEXT PRIMARY KEY,host TEXT NOT NULL,title TEXT NOT NULL,name TEXT NOT NULL,
            author TEXT NOT NULL,source TEXT NOT NULL,checked INTEGER NOT NULL);
        CREATE INDEX IF NOT EXISTS link_title ON links(name);
        CREATE TABLE IF NOT EXISTS daily_seen(
            target TEXT PRIMARY KEY, expires INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS daily_runs(
            slot INTEGER PRIMARY KEY,started INTEGER NOT NULL,attempt INTEGER NOT NULL,
            due INTEGER NOT NULL,phase TEXT NOT NULL,gh TEXT NOT NULL DEFAULT '',
            web TEXT NOT NULL DEFAULT '',repos INTEGER DEFAULT 0,files INTEGER DEFAULT 0,
            sites INTEGER DEFAULT 0,links INTEGER DEFAULT 0);
        """)
        self.warning=""

    def close(self):
        self.db.close()

    def known(self,repo):
        return self.db.execute("SELECT 1 FROM libraries WHERE repo=?",(repo,)).fetchone() is not None

    def record(self,repo,branch,rows,partial=False,builtin=False):
        if not check_repo(repo,branch) or not rows and not builtin:
            return False
        now=int(time.time())
        known=self.known(repo)
        if not known and not builtin:
            # Multiple forks often publish precisely the same files.
            if all(self.db.execute("SELECT 1 FROM books WHERE oid=? LIMIT 1",(row[-1],)).fetchone() for row in rows):
                return False
        try:
            with self.db:
                self.db.execute("""INSERT INTO libraries VALUES (?,?,?,?,?,?,?)
                  ON CONFLICT(repo) DO UPDATE SET branch=excluded.branch,checked=excluded.checked,
                  due=excluded.due,error=excluded.error,builtin=excluded.builtin""",
                  (repo,branch,now,now,now+21600,"部分目录" if partial else "",int(builtin)))
                if not partial:
                    self.db.execute("DELETE FROM books WHERE repo=?",(repo,))
                self.db.executemany("INSERT OR REPLACE INTO books VALUES(?,?,?,?,?,?,?)",
                                     ((repo,*r) for r in rows))
        except sqlite3.Error:
            self.warning="目录写入失败，请检查服务器磁盘空间"
            return False
        return not known

    def failed(self,repo,reason):
        try:
            with self.db:
                self.db.execute("UPDATE libraries SET due=?,error=? WHERE repo=?",
                                (int(time.time())+1800,reason,repo))
        except sqlite3.Error:
            self.warning="未能更新书库状态"

    def due(self):
        return self.db.execute("""SELECT repo,branch FROM libraries
            WHERE builtin=0 AND due<=? ORDER BY due LIMIT 2""",(int(time.time()),)).fetchall()

    def restore(self):
        for repo,due,reason in self.db.execute("SELECT repo,due,error FROM libraries WHERE builtin=1"):
            if repo in REPOS:
                rows=self.db.execute("SELECT name,stem,path,fmt,size,oid FROM books WHERE repo=?",(repo,)).fetchall()
                yield repo,(time.monotonic()+min(21600,max(0,due-time.time())),rows,reason)

    def find(self,q,writer):
        rows=self.db.execute("""SELECT l.repo,l.branch,b.name,b.stem,b.path,b.fmt,b.size,b.oid
             FROM libraries AS l JOIN books AS b ON l.repo=b.repo
             WHERE l.builtin=0 AND instr(b.name,?)>0""",(q,))
        for repo,branch,name,stem,path,fmt,size,oid in rows:
            if not check_repo(repo,branch) or not path_ok(path) or not OID.fullmatch(oid):
                continue
            rank=rank_name(q,writer,stem)
            if rank:
                page=f"https://github.com/{repo}/blob/{branch}/"+quote(path,safe="/")
                entry=File(stem,DISCOVERED,fmt,path,page,"",size,"",repo,oid,branch)
                yield rank,fmt=="epub",fmt=="pdf",entry

    def remember_link(self,f):
        try:
            host,url=web_url(f.where)
            if host in ("github.com","raw.githubusercontent.com","api.github.com"):
                return False
            if url.query or re.search(r"(?i)(/token/|/signed/|/session/|/auth/)",url.path):
                return False
            with self.db:
                new=self.db.execute("SELECT 1 FROM links WHERE host=? LIMIT 1",(host,)).fetchone() is None
                self.db.execute("INSERT OR REPLACE INTO links VALUES(?,?,?,?,?,?,?)",
                              (str(url),host,f.title,key(f.title),f.author,f.source,int(time.time())))
            return new
        except (Stop,sqlite3.Error) as exc:
            if isinstance(exc,sqlite3.Error):
                self.warning="网页索引写入失败"
            return False

    def known_links(self,q,author):
        rows=self.db.execute("SELECT url,title,author,source FROM links WHERE name=? ORDER BY checked DESC LIMIT 12",(key(q),))
        return [(u,t,a,s,u) for u,t,a,s in rows if author_ok(author,a) and s in (ONLINE,OA)][:3]

    def site(self):
        hosts=[h for h, in self.db.execute("SELECT DISTINCT host FROM links ORDER BY host")]
        if not hosts:
            return None
        host=hosts[getattr(self,"position",0)%len(hosts)]
        self.position=getattr(self,"position",0)+1
        if re.fullmatch(r"[a-z0-9.-]{3,250}",host):
            return host

    def stats(self):
        n,bad=self.db.execute("SELECT COUNT(*),COUNT(NULLIF(error,'')) FROM libraries WHERE builtin=0").fetchone()
        files=self.db.execute("SELECT COUNT(DISTINCT oid) FROM books").fetchone()[0]
        links,sites=self.db.execute("SELECT COUNT(*),COUNT(DISTINCT host) FROM links").fetchone()
        return n,bad,files,links,sites

    def describe(self):
        n,bad,files,links,sites=self.stats()
        lines=["📚 我的书库",f"GitHub 书库 {len(REPOS)+n} 个（内置 {len(REPOS)}，新增 {n}）",
               f"已索引 {files:,} 个不同文件",f"网页来源 {sites} 个 · 已收录 {links} 条公开链接"]
        if not files:
            lines.append("后台或首次搜书时同步内置目录。")
        if bad:
            lines.append(f"{bad} 个新库同步未完成，仍保留上次的目录。")
        latest=self.db.execute("""SELECT repo FROM libraries WHERE builtin=0
                               ORDER BY added DESC,rowid DESC LIMIT 6""").fetchall()
        if latest:
            lines.append("\n最近收录的书库")
            for repo, in latest:
                count=self.db.execute("SELECT COUNT(DISTINCT oid) FROM books WHERE repo=?",(repo,)).fetchone()[0]
                lines.append(f"{repo} · {count:,} 个文件")
        lines.append("\n每天自动搜库，发 /daily 看进度。文件数包含同一本书的不同版本。")
        if self.warning:
            lines.append(self.warning)
        return "\n".join(lines)

class Catalogs:
    def __init__(self,database=":memory:"):
        self.library=Library(database)
        self.cache=dict(self.library.restore())
        self.extra={}
        self.slots=asyncio.Semaphore(3)
        self.web_slots=asyncio.Semaphore(4)
        self.lock=asyncio.Lock()

    async def refresh(self,client):
        async with self.lock:
            sem=asyncio.Semaphore(4)
            async def update(repo,branch,builtin):
                until,old,reason=self.cache.get(repo,(0,[],""))
                if not check_repo(repo,branch) or (builtin and time.monotonic()<until):
                    return
                async with sem:
                    result=await guard(load_tree(client,repo),8)
                if isinstance(result,str) or (not result[0] and not builtin):
                    reason=result if isinstance(result,str) else "本次目录为空"
                    self.library.failed(repo,reason)
                    if builtin:
                        self.cache[repo]=(time.monotonic()+900,old,reason)
                    return
                rows,partial=result
                self.library.record(repo,branch,rows,partial,builtin)
                if builtin:
                    if partial:
                        rows=list({r[2]:r for r in old+rows}.values())
                    self.cache[repo]=(time.monotonic()+21600,rows,"部分目录" if partial else "")
            tasks=[update(r,b,True) for r,b in REPOS.items()]
            tasks.extend(update(r,b,False) for r,b in self.library.due())
            await asyncio.gather(*tasks)

    async def search(self,client,q,author):
        try:
            await asyncio.wait_for(self.refresh(client),10)
        except asyncio.TimeoutError:
            pass
        want,writer=key(q),key(author)
        found=list(self.library.find(want,writer))
        issues=[]
        ids=set()
        loaded=0
        for repo,branch in REPOS.items():
            _,rows,error=self.cache.get(repo,(0,[],"超时"))
            if rows:
                loaded+=1
            if error:
                issues.append(error)
            for name,stem,path,fmt,size,digest in rows:
                ids.add(digest)
                if want not in name:
                    continue
                rank=rank_name(want,writer,stem)
                if not rank:
                    continue
                url=f"https://github.com/{repo}/blob/{branch}/"+quote(path,safe="/")
                entry=File(stem,GH,fmt,path,url,"",size,"",repo,digest)
                found.append((rank,fmt=="epub",fmt=="pdf",entry))
        hits={}
        for *_,entry in sorted(found,key=lambda f:f[:3],reverse=True):
            hits.setdefault(entry.oid,entry)
        status=f"载入 {loaded}/{len(REPOS)} 内置库，{len(ids)} 个不同文件，含新增库共匹配 {len(hits)} 个"
        if issues:
            status+=" · "+"/".join(dict.fromkeys(issues))
        if not hits:
            async def refresh_link(args):
                async with self.web_slots:
                    return await guard(check_web(*args),5)
            rows=self.library.known_links(q,author)
            for f in await asyncio.gather(*(refresh_link(args) for args in rows)):
                if isinstance(f,File):
                    hits.setdefault(f.prefix,f)
            if rows:
                status+=f" · 网页复核通过 {len(hits)} 条"
        return list(hits.values())[:5],status

    async def learn(self,client,repo,branch,q,author,added):
        if (not check_repo(repo,branch) or repo.lower() in BUILTINS or self.library.known(repo)):
            return []
        until,result=self.extra.get((repo,branch),(0,None))
        if until<=time.monotonic():
            async with self.slots:
                result=await guard(load_tree(client,repo),7)
            if len(self.extra)>=16:
                self.extra.pop(next(iter(self.extra)))
            ttl=300 if isinstance(result,str) else 3600
            if isinstance(result,str) or len(result[0])<6000:
                self.extra[(repo,branch)]=(time.monotonic()+ttl,result)
        if isinstance(result,str):
            return result
        matches=list(from_catalog(repo,branch,result[0],q,author))
        if matches and not self.library.known(repo):
            if self.library.record(repo,branch,*result):
                added.append(repo)
            self.extra.pop((repo,branch),None)
        return matches

BUILTINS={n.lower() for n in REPOS}

# Extra sources are only queried after a directory miss, or for /web.
from urllib.parse import parse_qs,unquote
from contextlib import asynccontextmanager
import socket
import ipaddress
from sources import UA

ONLINE="网页"
OA="OpenAlex"
DISCOVERED="GitHub 扩展"
REPO_ID=re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9_.-]{1,100}")
BRANCH=re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,100}")

def check_repo(repo,branch):
    return (isinstance(repo,str) and REPO_ID.fullmatch(repo) and repo.split("/")[1] not in (".","..")
            and isinstance(branch,str) and BRANCH.fullmatch(branch))

def from_catalog(repo,branch,rows,q,author):
    want,writer=key(q),key(author)
    for name,stem,path,fmt,size,digest in rows:
        if want not in name:
            continue
        rank=rank_name(want,writer,stem)
        if not rank:
            continue
        page_url=f"https://github.com/{repo}/blob/{branch}/"+quote(path,safe="/")
        yield rank,File(stem,DISCOVERED,fmt,path,page_url,"",size,"",repo,digest,branch)

async def discover(client,q,author,catalogs,added):
    query=clean(re.sub(r'["\\:\x00-\x1f]'," ",q))
    kind="epub" if re.search(r"[\u3400-\u9fff]",q) else "pdf"
    params={"q":f'"{query}" {kind} in:readme size:>10000',"per_page":12}
    data=json.loads(await read(client,"https://api.github.com/search/repositories",params))
    candidates={}
    for item in data["items"]:
        repo=item.get("full_name","")
        branch=item.get("default_branch","")
        if item.get("private") or item.get("disabled") or not check_repo(repo,branch) or repo.lower() in BUILTINS or catalogs.library.known(repo):
            continue
        candidates[repo]=branch
        if len(candidates)==3:
            break
    groups=await asyncio.gather(*(catalogs.learn(client,repo,branch,q,author,added)
                                  for repo,branch in candidates.items()))
    good=[p for group in groups if isinstance(group,list) for p in group]
    failures=[g for g in groups if isinstance(g,str)]
    hits={}
    for rank,f in sorted(good,key=lambda p:(p[0],p[1].fmt=="epub"),reverse=True):
        hits.setdefault(f.oid,f)
    desc=f"查询 {len(groups)} 个新库，匹配 {len(hits)} 个文件"
    if failures:
        desc+=f"，{len(failures)} 个库失败（{failures[0]}）"
    return list(hits.values())[:4],desc

def web_url(url):
    if not isinstance(url,str) or len(url)>1400 or re.search(r"[\s\\\x00-\x1f\x7f]",url):
        raise Stop("网址异常")
    try:
        u=urlsplit(url)
        if u.scheme!="https" or u.username is not None or u.password is not None or u.port not in (None,443):
            raise Stop("只接受公开 HTTPS 地址")
        host=(u.hostname or "").encode("idna").decode("ascii").lower()
        if not re.fullmatch(r"(?:[a-z0-9][a-z0-9-]{0,62}\.)+[a-z]{2,63}",host):
            raise Stop("域名无效")
        if host.endswith((".local",".internal",".localhost",".home.arpa")):
            raise Stop("已忽略本地地址")
        if re.search(r"captcha|/login\b|/signin\b|/logout\b|/challenge\b",unquote(u.path),re.I):
            raise Stop("需验证或登录")
        return host,httpx.URL(url).copy_with(host=host,fragment=None)
    except (UnicodeError,ValueError,httpx.InvalidURL) as exc:
        raise Stop("无法解析网址") from exc

async def public_ipv4(host):
    infos=await asyncio.get_running_loop().getaddrinfo(host,443,family=socket.AF_INET,type=socket.SOCK_STREAM)
    for row in infos:
        addr=ipaddress.IPv4Address(row[4][0])
        if not addr.is_global or addr.is_multicast or addr.is_reserved or addr.is_loopback or addr.is_link_local:
            continue
        return str(addr)
    raise Stop("不是公网地址")

@asynccontextmanager
async def web_stream(url,probe=True):
    # Resolve once per hop, connect to that public IP only, and verify TLS against
    # the original DNS name. No shared cookies, redirects, proxies or credentials.
    for hop in range(4):
        host,original=web_url(url)
        ip=await asyncio.wait_for(public_ipv4(host),3)
        headers={"Host":host,"Accept-Encoding":"identity","User-Agent":UA}
        if probe:
            headers["Range"]="bytes=0-4095" if re.search(r"(?i)\.(pdf|txt|epub)$",original.path) else "bytes=0-196607"
        async with httpx.AsyncClient(trust_env=False,follow_redirects=False,timeout=5 if probe else 22) as bare:
            async with bare.stream("GET",original.copy_with(host=ip),headers=headers,
                                   extensions={"sni_hostname":host}) as r:
                if r.is_redirect:
                    url=urljoin(str(original),r.headers.get("location",""))
                    continue
                if r.status_code!=200 and not (probe and r.status_code==206):
                    raise Stop("附件 HTTP "+str(r.status_code))
                if r.headers.get("content-encoding","identity").lower()!="identity":
                    raise Stop("文件编码异常")
                yield r
                return
    raise Stop("附件跳转过多")

def web_size(r):
    if r.status_code==206:
        m=re.fullmatch(r"bytes 0-\d+/(\d+|\*)",r.headers.get("content-range",""),re.I)
        if not m:
            raise Stop("附件分段异常")
        n=int(m[1]) if m[1].isdigit() else 0
    else:
        n=int(r.headers.get("content-length") or 0)
    if n and not 1024<=n<=MAX_BYTES:
        raise Stop("附件过小或超过 49 MB")
    return n

def identify_web(head,mime,url):
    mime=mime.split(";")[0].strip().lower()
    if "html" in mime or "json" in mime or "xml" in mime:
        raise Stop("网页不是电子书")
    if head.startswith(b"%PDF-"):
        return "pdf"
    if head.startswith(b"PK\x03\x04") and b"application/epub+zip" in head:
        return "epub"
    if (mime=="text/plain" and urlsplit(url).path.lower().endswith(".txt") and len(head)>=1024
        and b"\x00" not in head and b"<" not in head and not head.startswith((b"MZ",b"PK"))):
        return "txt"
    raise Stop("未识别到电子书文件头")

def landing_file(data,base,title):
    root=page(data.decode("utf-8-sig",errors="replace"))
    headings=[clean(n.text_content()) for n in root.xpath("//h1|//title")]
    if not any(score(title,re.split(r"\s+[|–—-]\s+",h,1)[0])>=.9 for h in headings):
        raise Stop("详情页书名不匹配")
    choices={}
    for link in root.xpath("//a[@href]")[:200]:
        try:
            host,target=web_url(urljoin(base,link.get("href")))
        except (Stop,ValueError):
            continue
        if host!=urlsplit(base).hostname:
            continue
        stem,_,ext=unquote(target.path.rsplit("/",1)[-1]).rpartition(".")
        label=clean(link.text_content())
        if ext.lower() not in FORMATS or re.search(r"(?i)sample|preview|summary|目录|试读|样章|节选|导读|书评",stem+" "+label):
            continue
        choices[str(target)]=bool(rank_name(key(title),"",stem) or score(title,label)>=.9)
    for target,matched in choices.items():
        if matched or len(choices)==1:
            return target
    raise Stop("未找到与书名相符的公开文件")

async def check_web(url,title,author,source,page_url,landing=True):
    async with web_stream(url) as r:
        mime=r.headers.get("content-type","")
        html_page="html" in mime.lower()
        if html_page and not landing:
            raise Stop("下载链接返回网页")
        if not html_page:
            n=web_size(r)
        head=bytearray()
        for_limit=196608 if html_page else 4096
        async for block in r.aiter_bytes(1024):
            head.extend(block)
            if len(head)>=for_limit:
                break
        if not html_page:
            fmt=identify_web(head,mime,url)
            return File(title,source,fmt,url,page_url,author,n,prefix=hashlib.sha256(head).hexdigest())
    target=landing_file(head,url,title)
    return await check_web(target,title,author,source,page_url,False)

async def get_web(f,fp):
    async with web_stream(f.where,False) as r:
        n=web_size(r)
        async for chunk in r.aiter_bytes(65536):
            if fp.tell()+len(chunk)>MAX_BYTES:
                raise Stop("文件超过 49 MB")
            fp.write(chunk)
        if n and fp.tell()!=n:
            raise Stop("文件不完整")
    validate(f,fp)
    if not f.prefix or hashlib.sha256(fp.read(4096)).hexdigest()!=f.prefix:
        raise Stop("文件已改变，请重新搜索")
    fp.seek(0)

def web_candidates(text,q,author):
    root=page(text)
    if root.xpath('//form[contains(@action,"anomaly") or contains(@id,"challenge")]'):
        raise Stop("搜索引擎需要验证")
    anchors=root.xpath('//a[contains(@class,"result__a") or contains(@class,"result-link")]')
    if not anchors and "no results" not in text.lower() and "没有找到" not in text:
        raise Stop("搜索结果页未识别")
    out={}
    for a in anchors[:12]:
        url=urljoin("https://html.duckduckgo.com/",a.get("href",""))
        try:
            u=urlsplit(url)
            if (u.hostname or "").endswith(".duckduckgo.com") or u.hostname=="duckduckgo.com":
                url=parse_qs(u.query).get("uddg",[""])[0]
            host,normalized=web_url(url)
            url=str(normalized)
            stem=unquote(urlsplit(url).path.rsplit("/",1)[-1]).rsplit(".",1)[0]
            label=clean(a.text_content())
            base=re.sub(r"(?i)^(?:\[?(?:pdf|epub|txt)\]?\s*[-:：]?\s*)","",label)
            base=re.split(r"\s+[|｜–—-]\s+",base,1)[0]
            if re.search(r"sample|preview|summary|摘要|节选|样章|试读|论文|导读|研究|读后感|书评",label+" "+stem,re.I):
                continue
            if not (rank_name(key(q),"",stem) or score(q,base)>=.9 or score(q,label)>=.9):
                continue
            if author and not author_ok(author,stem+" "+label):
                continue
            if host=="github.com" and "/blob/" in url:
                m=re.fullmatch(r"/([^/]+/[^/]+)/blob/([^/]+)/(.+)",urlsplit(url).path)
                if not m or not check_repo(m[1],m[2]) or not path_ok(unquote(m[3])):
                    continue
                url=GIT_RAW+m[1]+"/"+m[2]+"/"+m[3]
            out[url]=(url,q,author,ONLINE,str(normalized))
        except (Stop,ValueError):
            continue
    return list(out.values())[:5]

async def search_ddg(client,q,author,site=None):
    term='"'+q.replace('"',' ')+'" (filetype:pdf OR filetype:epub OR filetype:txt)'
    if site:
        term="site:"+site+" "+term
    data=await read(client,"https://html.duckduckgo.com/html/",{"q":term})
    return web_candidates(data,q,author)

async def search_oa(client,q,author):
    params={"search":q,"filter":"type:book,is_oa:true","per_page":8,
            "select":"title,authorships,best_oa_location,locations"}
    data=json.loads(await read(client,"https://api.openalex.org/works",params))
    results={}
    for work in data["results"]:
        title=clean(work.get("title"))
        names=clean([(a.get("author") or {}).get("display_name","") for a in work.get("authorships",[])[:3]])
        if not author_ok(author,names) or score(q,title)<.9:
            continue
        for loc in [work.get("best_oa_location")]+(work.get("locations") or []):
            if not loc or loc.get("is_oa") is not True or not loc.get("pdf_url"):
                continue
            try:
                url=str(web_url(loc["pdf_url"])[1])
                page_url=str(web_url(loc.get("landing_page_url") or url)[1])
            except Stop:
                continue
            results[url]=(url,title,names,OA,page_url)
            break
    return list(results.values())[:3]

async def online_search(engine,q,author):
    client=engine.client
    added=[]
    sites=[]
    lib=engine.catalogs.library
    async def learn_direct(f):
        if not f.where.startswith(GIT_RAW):
            if lib.remember_link(f):
                sites.append(urlsplit(f.where).hostname)
            return
        parts=urlsplit(f.where).path.strip("/").split("/")
        if len(parts)>=4:
            await engine.catalogs.learn(client,"/".join(parts[:2]),parts[2],q,author,added)
    async def probe(provider,search):
        inputs=await guard(search,7)
        if isinstance(inputs,str):
            engine.last[provider]=inputs
            return []
        async def one(args):
            async with engine.catalogs.web_slots:
                return await guard(check_web(*args),6)
        output=await asyncio.gather(*(one(x) for x in inputs))
        valid=[f for f in output if isinstance(f,File)]
        if valid:
            await asyncio.gather(*(guard(learn_direct(f),4) for f in valid))
        engine.last[provider]=f"候选 {len(inputs)}，文件头通过 {len(valid)}"
        return valid
    async def extra():
        result=await guard(discover(client,q,author,engine.catalogs,added),12)
        if isinstance(result,str):
            engine.last[DISCOVERED]=result
            return []
        hits,engine.last[DISCOVERED]=result
        return hits
    names=["DuckDuckGo",OA,DISCOVERED]
    calls=[probe(names[0],search_ddg(client,q,author)),probe(OA,search_oa(client,q,author)),extra()]
    site=lib.site()
    if site:
        names.append("已收录网站")
        calls.append(probe(names[-1],search_ddg(client,q,author,site)))
    groups=await asyncio.gather(*(guard(call,14) for call in calls))
    notes=[]
    if added:
        notes.append(f"新增 {len(added)} 个书库")
    if sites:
        notes.append(f"新增 {len(sites)} 个网页来源")
    if notes:
        engine.last["自动收录"]="，".join(notes)
    hits={}
    for name,group in zip(names,groups):
        if isinstance(group,str):
            engine.last[name]=group
        else:
            for f in group:
                hits.setdefault(f.oid or f.prefix,f)
    return list(hits.values())[:6]

def git_urls(entry):
    branch=REPOS.get(entry.repo) if entry.source==GH else entry.branch
    if (entry.source not in (GH,DISCOVERED) or not check_repo(entry.repo,branch) or not OID.fullmatch(entry.oid) or not path_ok(entry.where)
        or not 1024<=entry.size<=MAX_BYTES or entry.fmt not in FORMATS):
        raise Stop("目录记录无效")
    path=quote(entry.where,safe="/")
    return (GIT_RAW+entry.repo+"/"+branch+"/"+path,
            GIT_API+entry.repo+"/git/blobs/"+entry.oid)

async def get_git(client,entry,fp):
    why="文件不可用"
    for url in git_urls(entry):
        fp.seek(0)
        fp.truncate()
        try:
            await asyncio.wait_for(fetch(client,url,entry,fp),35)
            validate(entry,fp)
            digest=hashlib.sha1(("blob "+str(entry.size)+"\0").encode(),usedforsecurity=False)
            while block:=fp.read(65536):
                digest.update(block)
            if digest.hexdigest()!=entry.oid:
                raise Stop("附件与目录版本不一致，已停止发送")
            fp.seek(0)
            return
        except Stop as exc:
            why=str(exc)
        except (httpx.HTTPError,asyncio.TimeoutError):
            why="文件连接失败或超时"
    raise Stop(why)

REMOTE=(Z,W,L)
DETAIL_PATH={
    Z:r"/book/[^/]+", W:r"/(?:book|md5)/[^/]+",
    L:r"/(?:edition\.php|edition/|book/|fiction/|ads\.php|file\.php)",
}

def public_links(root,site,base):
    files,follow=[],[]
    for link in root.xpath('//a[@href]'):
        try:
            u=urljoin(base,link.get("href").strip()).split("#",1)[0]
            if not trusted(u,site):
                continue
            path=urlsplit(u).path.lower()
        except ValueError:
            continue
        label=clean(link.text_content()).lower()
        if re.search(r"sample|preview|cover|login|signin|captcha|subscribe|试读|预览|登录|购买",u.lower()+" "+label):
            continue
        if site==L and path=="/ads.php" and u!=base:
            follow.append(u)
        elif (re.match(r"^/(?:dl/|download(?:[./]|$)|get\.php$|download_file/|fast_download/|slow_download/)",path)
              or re.search(r"\.(pdf|epub|txt)$",path)):
            if u not in files:
                files.append(u)
    return files,follow

async def sniff(client,site,url,book):
    """Read a small prefix before offering a file. Do not accept a challenge page."""
    start=url
    for _ in range(3):
        if not trusted(url,site):
            raise Stop("非本站文件或需登录")
        async with client.stream("GET",url,headers={"Range":"bytes=0-4095","Accept-Encoding":"identity"},
                                 follow_redirects=False,timeout=5) as r:
            if r.is_redirect:
                url=urljoin(url,r.headers.get("location",""))
                continue
            if r.status_code not in (200,206):
                raise Stop(f"附件 HTTP {r.status_code}")
            mime=r.headers.get("content-type","").lower().split(";")[0].strip()
            if "html" in mime or "json" in mime:
                raise Stop("附件返回网页或验证")
            if r.headers.get("content-encoding","identity").lower()!="identity":
                raise Stop("附件编码未识别")
            if r.status_code==206:
                match=re.fullmatch(r"bytes 0-\d+/(\d+|\*)",r.headers.get("content-range",""),re.I)
                if not match:
                    raise Stop("附件分段信息异常")
                size=int(match[1]) if match[1].isdigit() else 0
            else:
                size=int(r.headers.get("content-length") or 0)
            if size>MAX_BYTES:
                raise Stop("附件超过 49 MB")
            head=bytearray()
            async for chunk in r.aiter_bytes(512):
                head.extend(chunk)
                if len(head)>=1024:
                    break
            if head.startswith(b"%PDF-"):
                fmt="pdf"
            elif head.startswith(b"PK\x03\x04") and (b"application/epub+zip" in head or mime==FORMATS["epub"]):
                fmt="epub"
            elif (head and mime=="text/plain" and urlsplit(url).path.lower().endswith(".txt")
                  and b"\x00" not in head and b"<" not in head):
                fmt="txt"
            else:
                raise Stop("没有可确认的电子书文件头")
            return File(book.title,site,fmt,start,book.url,book.author,size)
    raise Stop("附件跳转过多")

async def site_file(client,site,books):
    reason="未发现本站直接文件"
    for book in books[:2]:
        if not trusted(book.url,site) or not re.match(DETAIL_PATH[site],urlsplit(book.url).path,re.I):
            continue
        details=[u for kind,u in book.public_files if kind=="detail" and trusted(u,site)
                 and urlsplit(u).path=="/ads.php"] if site==L else []
        target=details[0] if len(details)==1 else book.url
        root=page(await read(client,target))
        urls,follow=public_links(root,site,target)
        if not urls and follow:
            sub=follow[0]
            urls,_=public_links(page(await read(client,sub)),site,sub)
        for url in urls[:2]:
            try:
                return await sniff(client,site,url,book)
            except Stop as exc:
                reason=str(exc)
                if any(x in reason for x in ("403","429","验证","登录")):
                    raise
    return reason

async def remote_files(client,rows,results):
    sites=[n for n in REMOTE if n in rows and rows[n].items]
    hits=await asyncio.gather(*(guard(site_file(client,n,rows[n].items),6) for n in sites))
    out=[]
    for name,hit in zip(sites,hits):
        if isinstance(hit,File):
            out.append(hit)
            results[name+" 附件"]="已识别 "+hit.fmt.upper()
        else:
            results[name+" 附件"]=hit
    return out

def on_shelf(q):
    results=[]
    if not SHELF.is_dir() or SHELF.is_symlink():
        return []
    for p in SHELF.iterdir():
        ext=p.suffix[1:].lower()
        if ext not in FORMATS or key(q) not in key(p.stem) or p.is_symlink() or not p.is_file():
            continue
        if not score(q,p.stem) and not score(q,re.split(r"[-_｜|]",p.stem,1)[0]):
            continue
        size=p.stat().st_size
        if 0<size<=MAX_BYTES:
            results.append(File(p.stem,"本地",ext,p.name,size=size))
    return sorted(results,key=lambda f:score(q,f.title),reverse=True)[:4]

def gutenberg(number,title,author,language,formats):
    title=clean(title)+(" · "+language if language else "")
    return [File(title,"古腾堡",fmt,str(number),f"https://www.gutenberg.org/ebooks/{number}",
                 author,license="Project Gutenberg · 美国公版标记") for fmt in formats]

async def gutendex(client,q):
    variants=list(dict.fromkeys([q,q.translate(TRAD)]))
    results=await asyncio.gather(*(guard(guten_search(client,q,variant),6) for variant in variants))
    out={}
    for result in results:
        if isinstance(result,list):
            for f in result:
                out.setdefault((f.where,f.fmt),f)
    if not out and all(isinstance(r,str) for r in results):
        raise Stop(results[0])
    return list(out.values())[:4]

async def guten_search(client,q,variant):
    data=json.loads(await read(client,"https://gutendex.com/books/",
                                {"search":variant,"copyright":"false"}))
    out=[]
    for row in sorted(data["results"],key=lambda r:score(q,r.get("title")),reverse=True):
        n=row.get("id")
        if (type(n)!=int or not 0<n<10000000 or row.get("copyright") is not False
            or row.get("media_type")!="Text" or score(q,row.get("title"))<.62):
            continue
        names=clean([a.get("name") for a in row.get("authors",[])])
        types=row.get("formats") or {}
        formats=["epub"] if "application/epub+zip" in types else []
        if any(m.startswith("text/plain") for m in types):
            formats.append("txt")
        out.extend(gutenberg(n,row["title"],names,clean(row.get("languages")),formats))
        if len(out)>=4:
            break
    return out[:4]

def restricted(d):
    return any(clean(d.get(x)).lower() not in ("","false","0","no","none")
               for x in ("is_dark","private","access-restricted-item","is_restricted","requires_login"))

def license_url(meta):
    for field in ("licenseurl","rights"):
        value=clean(meta.get(field)).strip().rstrip("/")
        if re.fullmatch(r"https?://(?:www\.)?creativecommons\.org/(?:publicdomain/(?:zero|mark)/1\.0|licenses/by(?:-sa)?/[1-4]\.0)",value,re.I):
            return value
    return ""

async def archive_files(client,identifier,q):
    if not re.fullmatch(r"[A-Za-z0-9_][a-zA-Z0-9._-]{0,160}",identifier):
        return []
    data=json.loads(await read(client,"https://archive.org/metadata/"+identifier))
    meta=data.get("metadata",{})
    license=license_url(meta)
    title=clean(meta.get("title"))
    if (not license or meta.get("identifier")!=identifier or meta.get("mediatype")!="texts"
        or restricted(data) or restricted(meta) or score(q,title)<.62):
        return []
    files={}
    for item in data.get("files",[]):
        name=item.get("name","")
        fmt=name.rsplit(".",1)[-1].lower()
        if (fmt not in FORMATS or restricted(item) or re.search(r'[/\\\x00-\x1f]',name)
            or re.search(r'(?i)(?:_encrypted|_lcp|\.lcp|_preview|_sample|_meta|_files|_logs?|_rules|_scandata|_contents|_marc|_abbyy|_chocr)\.',name)):
            continue
        if fmt=="txt" and not (name.lower().endswith("_djvu.txt") or name==identifier+".txt"):
            continue
        if any(t in clean(item.get("format")).lower() for t in ("encrypted","restricted","sample","preview","lcp")):
            continue
        try:
            size=int(item.get("size",0))
        except (ValueError,TypeError):
            continue
        if not 0<size<=MAX_BYTES:
            continue
        candidate=File(title,"IA",fmt,"https://archive.org/download/"+identifier+"/"+quote(name,safe=""),
                       "https://archive.org/details/"+identifier,clean(meta.get("creator")),size,license)
        if fmt not in files or name.startswith(identifier+"."):
            files[fmt]=candidate
    return [files[t] for t in FORMATS if t in files]

async def available(client,q,replies,guten,author=""):
    if as_doi(q):
        return [],""
    ids=[]
    if A in replies:
        for book in replies[A].items:
            if book.url.startswith("https://archive.org/details/"):
                ids.append(book.url.rsplit("/",1)[-1])
    parts=await asyncio.gather(*(guard(archive_files(client,i,q),5) for i in ids[:3]))
    try:
        personal=on_shelf(q)
    except OSError:
        personal=[]
    google=[]
    if G in replies:
        for book in replies[G].items:
            for fmt,url in book.public_files:
                if url.startswith("http://books.google.com/"):
                    url="https:"+url[5:]
                try:
                    if fmt in ("pdf","epub") and trusted(url,"Google") and len(url)<=2048:
                        google.append(File(book.title,"Google",fmt,url,book.url,book.author,
                                           license="Google Books · 公版标记"))
                except ValueError:
                    continue
    sources=[personal]+[p for p in parts if isinstance(p,list)]+[guten if isinstance(guten,list) else [],google]
    files=[]
    for idx in range(4):
        for group in sources:
            if idx<len(group) and group[idx] not in files:
                f=group[idx]
                if author_ok(author,f.title if f.source=="本地" else f.author):
                    files.append(f)
    note=[]
    if isinstance(guten,str):
        note.append("古腾堡目录"+guten)
    if any(isinstance(p,str) for p in parts):
        note.append("部分 IA 文件清单未取得")
    return files[:8],"，".join(note)

class Tickets:
    def __init__(self):
        self.items={}

    def buttons(self,files):
        now=time.monotonic()
        self.items={k:v for k,v in self.items.items() if v[0]>now}
        rows=[]
        for i,f in enumerate(files,1):
            if len(self.items)>=200:
                del self.items[next(iter(self.items))]
            code="book:"+secrets.token_urlsafe(12)
            self.items[code]=(now+1800,f)
            size=f" · {f.size/1e6:.1f} MB" if f.size else ""
            label=f"⬇ {i} · {f.fmt.upper()} · {f.source}{size}"
            if f.source in (GH,DISCOVERED):
                label=f"⬇ {i} · {f.title[:18]} · {f.fmt.upper()}{size}"
            rows.append([{"text":label,"callback_data":code}])
        return {"inline_keyboard":rows} if rows else None

    def get(self,code):
        exp,f=self.items.get(code,(0,None))
        return f if exp>time.monotonic() else None

def trusted(url,source):
    u=urlsplit(url)
    if u.scheme!="https" or u.username is not None or u.password is not None or u.port not in (443,None):
        return False
    if not u.hostname or "\\" in url or any(c.isspace() for c in url):
        return False
    if source in (GH,DISCOVERED):
        return u.netloc in ("raw.githubusercontent.com","api.github.com")
    if source in REMOTE:
        return (len(url)<1500 and u.netloc==urlsplit(HOME[source]).netloc
                and not re.search(r"captcha|challenge|/login|/signin|/register|/logout",u.path,re.I))
    if source=="Google":
        return u.hostname in {"books.google.com","books.googleusercontent.com","books.googleapis.com"}
    if source=="IA":
        return u.hostname=="archive.org" or u.hostname.endswith(".archive.org")
    return source=="古腾堡" and any(url.startswith(base) for base in MIRRORS)

async def fetch(client,url,entry,fp):
    for _ in range(5):
        if not trusted(url,entry.source) or (entry.source in (GH,DISCOVERED) and url not in git_urls(entry)):
            raise Stop("跳转地址未经许可")
        headers={"Accept-Encoding":"identity"}
        if entry.source in (GH,DISCOVERED) and url.startswith(GIT_API):
            headers["Accept"]="application/vnd.github.raw+json"
        async with client.stream("GET",url,follow_redirects=False,timeout=25,headers=headers) as r:
            if r.is_redirect:
                url=urljoin(url,r.headers.get("location",""))
                continue
            if r.status_code!=200:
                raise Stop("文件暂不可取，HTTP "+str(r.status_code))
            mime=r.headers.get("content-type","").split(";")[0].lower().strip()
            if entry.source in (GH,DISCOVERED) and mime in ("application/vnd.github.raw+json","application/vnd.github.raw","text/plain"):
                mime=FORMATS[entry.fmt]
            if mime not in {FORMATS[entry.fmt],"application/octet-stream","application/zip",
                            "binary/octet-stream","application/x-epub+zip","application/x-pdf",""}:
                raise Stop("来源没有返回预期的电子书格式")
            length=int(r.headers.get("content-length") or 0)
            if entry.source in (GH,DISCOVERED) and length and length!=entry.size:
                raise Stop("文件与目录长度不符")
            if length>MAX_BYTES:
                raise Stop("文件超过 49 MB")
            if r.headers.get("content-encoding","identity").lower()!="identity":
                raise Stop("文件传输编码异常")
            async for chunk in r.aiter_bytes(65536):
                if fp.tell()+len(chunk)>(entry.size or MAX_BYTES):
                    raise Stop("文件超过 49 MB")
                fp.write(chunk)
            if length and fp.tell()!=length:
                raise Stop("下载不完整")
            return
    raise Stop("跳转过多")

def validate(entry,fp):
    length=fp.tell()
    if not length or length>MAX_BYTES or (entry.size and length!=entry.size):
        raise Stop("文件为空、过大或长度不符")
    fp.seek(0)
    head=fp.read(4096)
    if entry.fmt=="pdf":
        fp.seek(max(0,length-4096))
        if not head.startswith(b"%PDF-") or b"%%EOF" not in fp.read():
            raise Stop("PDF 结构不完整")
    elif entry.fmt=="epub":
        if not head.startswith(b"PK\x03\x04"):
            raise Stop("不是 EPUB 文件")
        try:
            with zipfile.ZipFile(fp) as z:
                mime=z.getinfo("mimetype")
                if (mime.file_size>80 or z.read(mime).strip()!=b"application/epub+zip"
                    or "META-INF/container.xml" not in z.namelist() or any(i.flag_bits&1 for i in z.infolist())):
                    raise Stop("EPUB 结构异常或已加密")
        except (KeyError,zipfile.BadZipFile,RuntimeError,NotImplementedError) as e:
            raise Stop("EPUB 文件损坏") from e
    elif entry.fmt=="txt":
        if (b"\0" in head or re.search(rb"<(?:!doctype|html|head|script|body|form)\b",head,re.I)
            or head.startswith((b"MZ",b"%PDF",b"PK\x03\x04"))):
            raise Stop("不是纯文本")
        if entry.source=="古腾堡" and b"project gutenberg" not in head.lower():
            raise Stop("没有识别到古腾堡文本")
    else:
        raise Stop("不支持的格式")
    fp.seek(0)

async def prepare(client,entry,fp):
    if entry.source=="本地":
        p=SHELF/entry.where
        if SHELF.is_symlink() or p.is_symlink() or p.resolve().parent!=SHELF.resolve() or not p.is_file():
            raise Stop("本地文件不存在")
        with p.open("rb") as src:
            while chunk:=src.read(65536):
                if fp.tell()+len(chunk)>MAX_BYTES:
                    raise Stop("文件超过 49 MB")
                fp.write(chunk)
        validate(entry,fp)
        return
    if entry.source in (ONLINE,OA):
        await get_web(entry,fp)
        return
    if entry.source in (GH,DISCOVERED):
        await get_git(client,entry,fp)
        return
    if entry.source in REMOTE or entry.source in ("IA","Google"):
        await fetch(client,entry.where,entry,fp)
        validate(entry,fp)
        return
    if entry.source!="古腾堡" or not entry.where.isdigit():
        raise Stop("来源无效")
    n=entry.where
    suffixes=["-images-3.epub","-images.epub"] if entry.fmt=="epub" else [".txt"]
    for suffix in suffixes:
        for base in MIRRORS:
            fp.seek(0)
            fp.truncate()
            try:
                await fetch(client,base+n+"/pg"+n+suffix,entry,fp)
                validate(entry,fp)
                return
            except (Stop,httpx.HTTPError) as exc:
                if "49 MB" in str(exc):
                    raise
    raise Stop("古腾堡镜像暂时无法提供该格式，请试另一格式或打开书目页")


# UTC+8. A day begins at 04:00 local, without depending on host time zone or tzdata.
from datetime import datetime,timezone,timedelta
CHINA=timezone(timedelta(hours=8))
DAY=86400
GH_TERMS=("电子书 in:name,description","中文 epub in:readme","文学 小说 in:description",
          "ebook epub in:readme","中文书籍 in:readme","txt 小说 in:readme",
          "pdf 书籍 in:description","open textbooks in:description","电子书 epub in:readme",
          "ebooks in:name","古籍 in:description","繁體中文 epub in:readme")
WEB_TERMS=("中文 公版书 电子书目录 epub 下载","public domain books OPDS open access catalog",
           "开放获取 图书 免费下载 书库 pdf","open textbooks library PDF download catalog",
           "繁體 公版電子書 書庫 epub 下載","free ebooks directory public domain epub index",
           "古籍 电子书库 PDF 全文下载")
NO_TITLE=re.compile(r"(?i)^(?:readme.*|licen[cs]e.*|changelog|authors?|robots|requirements.*|package|index|contents?|copyright|download|fulltext|pdf|epub|txt|点击下载|下载|全文|目录|说明|使用说明|[0-9_-]+)$")

def book_title(title):
    return (1<len(title)<=200 and key(title) and not NO_TITLE.fullmatch(title)
            and not re.search(r"(?i)sample|preview|试读|样章|节选|验证码|\.exe|[\x00-\x1f]",title))

def catalog_urls(text):
    root=page(text)
    if root.xpath('//form[contains(@action,"anomaly") or contains(@id,"challenge")]'):
        raise Stop("需验证")
    anchors=root.xpath('//a[contains(@class,"result__a") or contains(@class,"result-link")]')
    if not anchors and "no results" not in text.lower() and "没有找到" not in text:
        raise Stop("未能识别结果页")
    out={}
    for a in anchors[:20]:
        try:
            url=urljoin("https://html.duckduckgo.com/",a.get("href",""))
            parts=urlsplit(url)
            if parts.hostname=="duckduckgo.com" or (parts.hostname or "").endswith(".duckduckgo.com"):
                url=parse_qs(parts.query).get("uddg",[""])[0]
            host,u=web_url(url)
            if host not in ("github.com","raw.githubusercontent.com","api.github.com") and not re.search(r"(?i)\.(pdf|epub|txt|zip)$",u.path):
                out.setdefault(host,str(u))
        except (Stop,ValueError):
            continue
    return list(out.values())

def index_links(body,mime,url):
    host,_=web_url(url)
    def entries():
        if ("xml" in mime and "html" not in mime) or re.search(br"<feed[\s>]",body[:1024]):
            from lxml import etree
            parser=etree.XMLParser(no_network=True,resolve_entities=False,load_dtd=False)
            root=etree.fromstring(body,parser)
            for entry in root.findall("{*}entry"):
                title=entry.findtext("{*}title") or ""
                author=entry.findtext("{*}author/{*}name") or ""
                for link in entry.findall("{*}link"):
                    if link.get("rel") in ("http://opds-spec.org/acquisition/open-access",
                                            "https://opds-spec.org/acquisition/open-access"):
                        yield link.get("href",""),title,author,True
        else:
            root=page(body.decode("utf-8","replace"))
            for a in root.xpath("//a[@href]")[:600]:
                yield a.get("href"),a.text_content(),"",False
    found={}
    for href,label,author,feed in entries():
        try:
            target,u=web_url(urljoin(url,href))
            if (target!=host or u.query or not href or
                re.search(r"(?i)/(token|signed|session|auth)/",u.path)):
                continue
            filename=u.path.rsplit("/",1)[-1]
            stem,_,ext=filename.rpartition(".")
            if not feed and ext.lower() not in FORMATS:
                continue
            label=re.sub(r"(?i)\s*(?:\.(pdf|epub|txt)|[\[(（](pdf|epub|txt)[\])）])$","",clean(label))
            title=label if book_title(label) else clean(stem)
            if book_title(title):
                found[str(u)]=(title,clean(author)[:100])
        except (Stop,ValueError):
            continue
    return found

async def read_index(url):
    async with web_stream(url) as r:
        mime=r.headers.get("content-type","").lower()
        if "html" not in mime and "xml" not in mime:
            raise Stop("非目录页面")
        body=bytearray()
        async for block in r.aiter_bytes(8192):
            body.extend(block)
            if len(body)>=196608:
                break
    return index_links(bytes(body),mime,url)

class Daily:
    """One durable run per Beijing 04:00 window. Never uses chat history."""
    def __init__(self,catalogs):
        self.catalogs=catalogs
        self.lib=catalogs.library
        self.db=self.lib.db

    @staticmethod
    def slot(now):
        return (int(now)+14400)//DAY

    def claim(self,now):
        slot=self.slot(now)
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if self.db.execute("SELECT 1 FROM daily_runs WHERE phase='进行中' AND due>?",(now,)).fetchone():
                return
            prev=self.db.execute("SELECT phase,attempt,due FROM daily_runs WHERE slot=?",(slot,)).fetchone()
            if prev and (prev[0] not in ("进行中","等待重试") or prev[2]>now):
                return
            attempt=prev[1]+1 if prev else 1
            self.db.execute("""INSERT INTO daily_runs(slot,started,attempt,due,phase)
                VALUES(?,?,?,?,'进行中') ON CONFLICT(slot) DO UPDATE SET started=excluded.started,
                attempt=excluded.attempt,due=excluded.due,phase='进行中'""",(slot,now,attempt,now+600))
            self.db.execute("DELETE FROM daily_runs WHERE slot<?",(slot-30,))
            self.db.execute("DELETE FROM daily_seen WHERE expires<=?",(now,))
        return slot,attempt

    def seen(self,target):
        return self.db.execute("SELECT 1 FROM daily_seen WHERE target=?",(target,)).fetchone()

    def remember(self,target,days):
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO daily_seen VALUES(?,?)",(target,int(time.time())+days*DAY))

    def mark(self,slot,counts):
        with self.db:
            self.db.execute("""UPDATE daily_runs SET repos=repos+?,files=files+?,
              sites=sites+?,links=links+? WHERE slot=?""",(*counts,slot))

    async def github(self,client,slot):
        candidates={}
        recent=0
        errors=[]
        for i,term in enumerate(("电子书 in:name,description",GH_TERMS[slot%len(GH_TERMS)])):
            params={"q":term+" size:>10000","per_page":30}
            if not i:
                params["sort"]="updated"
            else:
                params["page"]=1+(slot//len(GH_TERMS))%3
            text=await guard(read(client,"https://api.github.com/search/repositories",params))
            try:
                items=json.loads(text)["items"]
            except (ValueError,KeyError,TypeError):
                errors.append(text if len(text)<36 and "<" not in text and "{" not in text else "查询失败")
                if "403" in text or "429" in text:
                    break
                continue
            for item in items:
                repo,branch=item.get("full_name"),item.get("default_branch")
                if (not check_repo(repo,branch) or any(item.get(k) for k in ("private","fork","disabled"))
                    or repo.lower() in BUILTINS or self.lib.known(repo) or self.seen(repo.lower())):
                    continue
                if not i and recent>=5:
                    continue
                if not i:
                    recent+=1
                candidates.setdefault(repo.lower(),(repo,branch))
        checked=0
        unavailable=0
        probed=0
        accepted=0
        for name,(repo,branch) in list(candidates.items())[:10]:
            await asyncio.sleep(0.25)
            async with self.catalogs.slots:
                group=await guard(load_tree(client,repo),9)
            if isinstance(group,str):
                unavailable+=1
                if "额度" in group or "403" in group or "429" in group:
                    errors.append(group)
                    break
                if group in ("目录过大","HTTP 404","HTTP 451"):
                    self.remember(name,7)
                continue
            rows,partial=group
            checked+=1
            rows=[r for r in rows if book_title(r[1]) and r[4]>=16384]
            if len({r[0] for r in rows})<3 or len({r[-1] for r in rows})<3:
                self.remember(name,14)
                continue
            if self.lib.known(repo):
                continue
            unique={r[-1] for r in rows}
            if all(self.db.execute("SELECT 1 FROM books WHERE oid=? LIMIT 1",(oid,)).fetchone()
                   for oid in unique):
                self.remember(name,30)
                continue
            probed+=1
            # Verify a sample, not the full contents of every file in a new repository.
            for _,title,path,fmt,_,_ in sorted(rows,key=lambda r:r[3]=="txt")[:2]:
                url=GIT_RAW+repo+"/"+branch+"/"+quote(path,safe="/")
                f=await guard(check_web(url,title,"",ONLINE,url,False),7)
                if isinstance(f,File) and f.fmt==fmt:
                    break
            else:
                unavailable+=1
                continue
            if self.lib.known(repo):
                accepted+=1
            else:
                # A foreground search could have added files while the probe was in flight.
                new=sum(1 for oid in unique if not self.db.execute(
                    "SELECT 1 FROM books WHERE oid=? LIMIT 1",(oid,)).fetchone())
                if self.lib.record(repo,branch,rows,partial):
                    self.mark(slot,(1,new,0,0))
                    accepted+=1
                elif self.lib.warning:
                    raise Stop("目录保存失败")
        note=f"检查 {checked} 个目录"
        if unavailable:
            note+=f"，{unavailable} 个未能核验"
        if errors or (unavailable and not checked) or (probed and not accepted):
            raise Stop(note+"，"+(errors[0] if errors else "目录不可用"))
        return (note,)

    async def websites(self,client,slot):
        def cache_key(url):
            return hashlib.sha256(url.encode()).hexdigest()
        term=WEB_TERMS[slot%len(WEB_TERMS)]
        text=await read(client,"https://html.duckduckgo.com/html/",{"q":term})
        urls=[url for url in catalog_urls(text) if not self.seen(cache_key(url))][:5]
        checked=0
        for url in urls:
            links=await guard(read_index(url),8)
            if isinstance(links,str):
                if links in ("非目录页面","附件 HTTP 404"):
                    self.remember(cache_key(url),7)
                continue
            checked+=1
            if len({key(t) for t,a in links.values()})<2:
                self.remember(cache_key(url),7)
                continue
            valid={}
            probes=0
            for target,(title,author) in links.items():
                if self.db.execute("SELECT 1 FROM links WHERE url=?",(target,)).fetchone():
                    continue
                if key(title) in valid:
                    continue
                if probes>=6:
                    break
                probes+=1
                f=await guard(check_web(target,title,author,ONLINE,url,False),7)
                if isinstance(f,File):
                    valid[key(title)]=f
                if len(valid)>=4:
                    break
            if valid:
                host,_=web_url(url)
                if len({f.prefix for f in valid.values()})>=2 or self.db.execute("SELECT 1 FROM links WHERE host=?",(host,)).fetchone():
                    for f in valid.values():
                        if self.db.execute("SELECT 1 FROM links WHERE url=?",(f.where,)).fetchone():
                            continue
                        site=self.lib.remember_link(f)
                        if self.db.execute("SELECT 1 FROM links WHERE url=?",(f.where,)).fetchone():
                            self.mark(slot,(0,0,int(site),1))
                        elif self.lib.warning:
                            raise Stop("链接保存失败")
            self.remember(cache_key(url),3)
        if urls and not checked:
            raise Stop("候选页面均无法读取")
        return (f"检查 {checked} 个页面",)

    async def tick(self,client):
        claimed=self.claim(int(time.time()))
        if not claimed:
            return False
        slot,attempt=claimed
        gh,web=self.db.execute("SELECT gh,web FROM daily_runs WHERE slot=?",(slot,)).fetchone()
        async def part(previous,fn):
            if previous.startswith("✓"):
                return previous
            res=await guard(fn(client,slot),155)
            return ("⚠ "+res[:72]) if isinstance(res,str) else ("✓ "+res[0])
        try:
            if not gh.startswith("✓"):
                await guard(self.catalogs.refresh(client),30)
            gh,web=await asyncio.gather(part(gh,self.github),part(web,self.websites))
        except Exception:
            gh=web="⚠ 运行异常"
        now=int(time.time())
        ok=sum(s.startswith("✓") for s in (gh,web))
        due=(slot+1)*DAY-14400
        if ok<2 and attempt<3 and now+3600<due:
            phase="等待重试"
            due=now+3600
        else:
            phase=("失败","部分完成","已完成")[ok]
        with self.db:
            self.db.execute("UPDATE daily_runs SET phase=?,due=?,gh=?,web=? WHERE slot=?",
                            (phase,due,gh,web,slot))
        return True

    async def run(self,client):
        await asyncio.sleep(12)
        while True:
            try:
                await self.tick(client)
            except Exception as exc:
                print("每日搜库异常，将重新检查",type(exc).__name__,flush=True)
            await asyncio.sleep(30)

    def describe(self):
        lines=["⏰ 每日搜库 · 北京时间 04:00"]
        row=self.db.execute("""SELECT slot,started,attempt,due,phase,gh,web,repos,files,sites,links
                         FROM daily_runs ORDER BY slot DESC LIMIT 1""").fetchone()
        if not row:
            return lines[0]+"\n首次搜库即将开始，无需发送书名。"
        slot,start,attempt,due,phase,gh,web,repos,files,sites,links=row
        def stamp(ts):
            return datetime.fromtimestamp(ts,CHINA).strftime("%m-%d %H:%M")
        lines.extend([f"{stamp(start)} · 第 {attempt} 次尝试 · {phase}",
                      f"本轮新增书库 {repos} 个，索引 {files:,} 个不同文件",
                      f"新增网站 {sites} 个，核验并收录 {links} 条新链接"])
        if gh or web:
            lines.extend(["GitHub "+gh,"网页搜索 "+web])
        if slot<self.slot(time.time()):
            lines.append("等待补跑本轮搜库")
        elif phase!="进行中":
            lines.append(("下次重试 " if phase=="等待重试" else "下次搜库 ")+stamp(due))
        elif time.time()>=due:
            lines.append("正在等待恢复任务")
        lines.append("只保存目录与公开链接。发 /library 查看总量。")
        return "\n".join(lines)
''',
'bot.py':r'''"""Telegram private chat entry point. Python >= 3.10."""
import asyncio
import getpass
import tempfile
from contextlib import suppress
from downloads import Daily, Catalogs, GH, DISCOVERED, ONLINE, OA, online_search, remote_files, Tickets, available, gutendex, prepare, FORMATS, guard, Stop
import os
from pathlib import Path
import re
import secrets
import sys
import time
from html import escape

import httpx
from sources import Engine, Z,W,L,S,A,O,C,SLUM,HOME,UA, clean,key,search_url,as_doi,split_query,score,G,V,I

ROOT=Path(__file__).resolve().parent
STATE=Path(os.environ.get("CREDENTIALS_DIRECTORY",ROOT/"private"))
INTRO=("📚 BookScout 3.3 · 直接发书名\n"
       "指定作者请发「书名 | 作者」或「《书名》作者」。\n"
       "点文件按钮收取电子书，书目链接只用于查看详情。目录未命中时自动扩大搜索。\n"
       "每隔 6 小时按需轮流刷新目录，文件上限 49 MB。书名会发往外部检索服务，包括 DuckDuckGo、GitHub 和 OpenAlex。作者在本机筛选。\n\n"
       "搜索命中的公开书库会保存到这台服务器。普通网站只记录核验过的公开链接。\n"
       "/daily 每日自动搜库进度（北京时间 04:00）\n/library 我的书库和收录统计\n/web 书名 · 即使目录有结果也扩大搜索\n/paper 论文标题 或直接发 DOI\n/status 上次检索与站点状态\n/help 使用说明")
TRANSLATE={"UP":"在线","PROTECTED":"有验证","DOWN":"异常","DEGRADED":"不稳定",
           "UNKNOWN":"未知","COLLECTING":"收集中"}

def clip(value,n):
    s=clean(value)
    return s if len(s)<=n else s[:n-1]+"…"

def link(title,url):
    title=escape(title)
    if not url or not url.startswith("https://") or len(url)>400:
        return title
    return f'<a href="{escape(url,quote=True)}">{title}</a>'

def monitors(state):
    if isinstance(state,str):
        return link("SLUM",SLUM)+" 暂不可用 · "+escape(state)
    values, stamp=state
    rows=[n+" "+TRANSLATE.get(v,v) for n,v in values.items()]
    return link("SLUM",SLUM)+" · "+stamp+"\n"+"  /  ".join(rows)

def render_status(states,monitor,last=None):
    lines=["<b>站点状态</b> · 从机器人所在网络检测"]
    if last:
        lines=["<b>上次检索</b>"]+[escape(n+" · "+v) for n,v in last.items()]+[""]+lines
    lines += [link(n,HOME[n])+"　"+escape(s) for n,s in states.items()]
    return "\n".join(lines)+"\n\n"+monitors(monitor)+"\n首页有响应不代表搜索可用。监测仅列原域名。"

def render(q,replies,monitor=None):
    groups={}
    paper=C in replies and A not in replies
    for n,r in replies.items():
        for b in r.items:
            k=(key(b.title),key(b.author),b.year,b.doi.casefold())
            if k not in groups:
                groups[k]=(b,{})
            if b.url or n in (Z,W,L,S,A,O,C):
                groups[k][1][n]=b.url or search_url(n,q)
    if not groups:
        return "未查到相符的论文，可试 DOI。" if paper else "未找到匹配书目。可换用完整书名或去掉作者。"
    labels={V:"中文维基文库 · 在线读",I:"Apple Books · 商店"}
    def priority(pair):
        b,links=pair
        return V in links,score(q,b.title),bool(b.author),len(links)
    lines=["📄 <b>论文引文</b>" if paper else "📚 <b>书目与阅读入口</b>"]
    for i,(b,origins) in enumerate(sorted(groups.values(),key=priority,reverse=True)[:5],1):
        info=" · ".join(s for s in [clip(b.author,46),b.year,clip(b.doi,60)] if s)
        links=" / ".join(link(labels.get(n,n),u) for n,u in origins.items())
        lines.append(f"<b>{i}. {escape(clip(b.title,75))}</b>\n"+(escape(info)+"\n" if info else "")+links)
    return "\n\n".join(lines)

def file_list(files,note):
    if files:
        rows=["<b>📥 电子书 · 点击下方按钮收取</b>"]
        for i,f in enumerate(files,1):
            name=link(clip(f.title,42),f.page)
            author=" · "+escape(clip(f.author,22)) if f.author else ""
            source=escape(f.repo if f.source in (GH,DISCOVERED) else f.source)
            if f.source in (ONLINE,OA):
                from urllib.parse import urlsplit
                source+=" · "+escape(clip(urlsplit(f.where).hostname,45))
            rows.append(f"{i}. {name}{author} · {f.fmt.upper()} · {source}")
        rows.append("按钮 30 分钟内有效，点选后下载并检查文件。")
    else:
        rows=["这次没找到能直接发到 Telegram 的文件。"]
    if note:
        rows.append(escape(note))
    return "\n".join(rows)

async def find_files(engine,text,paper=False,preview=None,force_web=False):
    if paper or as_doi(text):
        return render(text,*await engine.search(text,paper=True))+"\n\n/status 查看检索详情",[]
    q,author=split_query(text)
    if not key(q) or (author and not key(author)):
        return "请发书名，或 书名 | 作者。",[]
    if not hasattr(engine,"catalogs"):
        engine.catalogs=Catalogs()
    extra=Engine(engine.client)
    extra.catalogs=engine.catalogs
    async def directory():
        result=await guard(engine.catalogs.search(engine.client,q,author),12)
        hits,status=([],result) if isinstance(result,str) else result
        if hits and preview:
            with suppress(Exception):
                await preview(hits)
        if hits and not force_web:
            return hits,status,False
        task=asyncio.create_task(online_search(extra,q,author))
        try:
            if preview and not hits:
                await asyncio.wait([task],timeout=1.5)
                if not task.done():
                    with suppress(Exception):
                        await preview([])
            found=await task
        except Exception as exc:
            extra.last["扩展检索"]="暂时失败"
            found=[]
        finally:
            if not task.done():
                task.cancel()
        if found and preview:
            with suppress(Exception):
                await preview(found)
        unique={}
        for f in found+hits:
            unique.setdefault(f.oid or f.prefix or f.where,f)
        return list(unique.values())[:6],status,True
    rows,gut,(files,info,expanded)=await asyncio.gather(engine.books(q,author),
        guard(gutendex(engine.client,q),7),directory())
    engine.last.update(extra.last)
    engine.last["GitHub 目录"]=info
    engine.last["古腾堡"]=gut if isinstance(gut,str) else ("有候选" if gut else "未检出")
    links,other=await asyncio.gather(guard(remote_files(engine.client,rows,engine.last),7),
                                     guard(available(engine.client,q,rows,gut,author),7))
    if isinstance(other,tuple):
        previous,note=other
        if note:
            engine.last["附件检查"]=note
    else:
        engine.last["附件检查"]=other
        previous=[]
    if isinstance(links,str):
        engine.last["三站附件"]=links
        links=[]
    files=files+previous[:1]+links+previous[1:]
    files=files[:8]
    note=""
    if expanded:
        ok=sum(1 for f in files if f.source in (DISCOVERED,ONLINE,OA))
        note=f"联网补查找到 {ok} 个候选附件。" if ok else "联网补查未取得其他附件。"
    elif files:
        note="想找其他版本，可发 /web 书名。"
    if "自动收录" in engine.last:
        note+="\n📚 "+engine.last["自动收录"]+"。用 /library 查看。"
    if engine.catalogs.library.warning:
        note+="\n"+engine.catalogs.library.warning
    body=file_list(files,note)
    if not files and (info.startswith("载入 0/") or not info.startswith("载入 ")):
        body+="\n部分目录未能载入，请查看 /status。"
    if any(r.items for r in rows.values()):
        body+="\n\n"+render(q,rows)
    return body+"\n\n/status 查看检索详情",files

def write_private(filename,value):
    STATE.mkdir(mode=0o700,exist_ok=True)
    temp=STATE/(filename+"."+secrets.token_hex(5))
    fd=os.open(temp,os.O_WRONLY|os.O_EXCL|os.O_CREAT,0o600)
    with os.fdopen(fd,"w",encoding="utf-8") as f:
        f.write(str(value))
    os.replace(temp,STATE/filename)

def setting(env,filename):
    path=STATE/filename
    return os.environ.get(env,"").strip() or (path.read_text(encoding="utf-8").strip() if path.exists() else "")

class TelegramError(Exception):
    def __init__(self,code,retry=4):
        self.code,self.retry=code,retry
        super().__init__("Telegram HTTP "+str(code))

class Telegram:
    def __init__(self,client,token):
        self.client=client
        self.base="https://api.telegram.org/bot"+token+"/"

    async def api(self,method,**params):
        r=await self.client.post(self.base+method,json=params,timeout=45 if method=="getUpdates" else 15)
        if r.status_code!=200:
            retry=4
            if r.status_code==429:
                retry=r.json().get("parameters",{}).get("retry_after",5)
            raise TelegramError(r.status_code,retry)
        data=r.json()
        if not data["ok"]:
            raise TelegramError(data.get("error_code",0))
        return data["result"]

    async def upload(self,chat,entry,fp):
        caption=f"{entry.title[:180]}\n{entry.author[:100]} · {entry.source} · {entry.fmt.upper()}".replace("\n · ","\n")
        if entry.page:
            caption+="\n"+entry.page
        if entry.license:
            caption+="\n"+entry.license
        for turn in range(2):
            fp.seek(0)
            response=await self.client.post(self.base+"sendDocument",
                data={"chat_id":str(chat),"caption":caption},
                files={"document":(entry.filename,fp,FORMATS[entry.fmt])},timeout=120)
            if response.status_code==429 and not turn:
                delay=response.json().get("parameters",{}).get("retry_after",4)
                if delay<=20:
                    await asyncio.sleep(delay+1)
                    continue
            if response.status_code!=200 or not response.json().get("ok"):
                raise TelegramError(response.status_code)
            return response.json()["result"]

    async def send(self,chat,text,mid=None,keyboard=None):
        params={"chat_id":chat,"text":text,"parse_mode":"HTML","link_preview_options":{"is_disabled":True}}
        if keyboard:
            params["reply_markup"]=keyboard
        if mid:
            params["message_id"]=mid
        try:
            return await self.api("editMessageText" if mid else "sendMessage",**params)
        except TelegramError as exc:
            if exc.code==429 and exc.retry<=30:
                await asyncio.sleep(exc.retry+1)
                return await self.api("editMessageText" if mid else "sendMessage",**params)
            if exc.code!=400:
                raise
            from html import unescape
            plain=unescape(re.sub(r"<[^>]+>","",text))
            return await self.api("sendMessage",chat_id=chat,text=plain[:2000],**({"reply_markup":keyboard} if keyboard else {}),link_preview_options={"is_disabled":True})

class Bot:
    def __init__(self,tg,engine,owner=0,pin=""):
        self.tg,self.engine,self.owner,self.pin=tg,engine,owner,pin
        self.last=0
        self.tickets=Tickets()
        self.running={}
        self.background=None

    async def deliver(self,uid,entry):
        mid=None
        try:
            msg=await self.tg.send(uid,"正在取书 · "+escape(clip(entry.title,56))+" · "+entry.fmt.upper())
            mid=msg["message_id"]
            with tempfile.TemporaryFile(mode="w+b") as fp:
                await asyncio.wait_for(prepare(self.engine.client,entry,fp),100)
                with suppress(Exception):
                    await self.tg.send(uid,f"正在发送 · {fp.seek(0,2)/1e6:.2f} MB",mid)
                await asyncio.wait_for(self.tg.upload(uid,entry,fp),180)
            self.engine.last["最近发送"]="已发送 "+entry.source+" "+entry.fmt.upper()
            with suppress(Exception):
                await self.tg.api("deleteMessage",chat_id=uid,message_id=mid)
            return
        except Stop as e:
            why=str(e)
        except TelegramError as e:
            why="Telegram 未能接收文件，状态码 "+str(e.code)
        except (asyncio.TimeoutError,httpx.HTTPError):
            why="网络中断或超时，请先检查是否已收到文件。"
        except Exception as e:
            why="文件处理失败，请尝试其他格式。"
            print("文件处理失败",type(e).__name__,flush=True)
        self.engine.last["最近发送"]=entry.source+" · "+why
        if entry.page:
            why+="\n"+link("打开对应版本书目页",entry.page)
        with suppress(Exception):
            await self.tg.send(uid,escape(clip(entry.title,50))+" · "+why,mid)

    async def callback(self,cb):
        chat=(cb.get("message") or {}).get("chat",{})
        who=cb.get("from",{})
        if not self.owner or who.get("id")!=self.owner or who.get("is_bot") or chat.get("id")!=self.owner or chat.get("type")!="private":
            return
        code=cb.get("data","")
        f=self.tickets.get(code)
        if not f:
            tip="按钮已过期或机器人已重启，请重新搜书。"
        elif f in self.running:
            tip="这本书正在发送，请稍候。"
        elif len(self.running)>=2:
            tip="已有两个文件在处理，请稍后再点。"
        else:
            tip="正在取书…"
            task=asyncio.create_task(self.deliver(self.owner,f))
            self.running[f]=task
            task.add_done_callback(lambda _: self.running.pop(f,None))
        with suppress(Exception):
            await self.tg.api("answerCallbackQuery",callback_query_id=cb["id"],text=tip)


    async def handle(self,update):
        if "callback_query" in update:
            return await self.callback(update["callback_query"])
        msg=update.get("message") or {}
        chat=msg.get("chat",{})
        sender=msg.get("from",{})
        uid=sender.get("id")
        if not uid or sender.get("is_bot") or chat.get("type")!="private" or chat.get("id")!=uid:
            return
        text=clean(msg.get("text"))
        if not self.owner:
            if not self.pin or text!="/start "+self.pin:
                return
            write_private("owner",uid)
            self.owner,self.pin=uid,""
            print("已绑定个人账号。",flush=True)
            return await self.tg.send(uid,"✅ 配对成功\n\n"+INTRO)
        if uid!=self.owner:
            return
        if text in ("/start","/help") or text.startswith("/start "):
            return await self.tg.send(uid,INTRO)
        if text in ("/library","/daily"):
            if not hasattr(self.engine,"catalogs"):
                self.engine.catalogs=Catalogs()
            catalogs=self.engine.catalogs
            report=Daily(catalogs).describe() if text=="/daily" else catalogs.library.describe()
            return await self.tg.send(uid,escape(report))
        force_web=text.startswith("/web ")
        if text=="/web":
            return await self.tg.send(uid,"请发 /web 书名 或 /web 书名 | 作者。")
        if force_web:
            text=text[5:].strip()
        paper=not force_web and text.startswith("/paper ")
        if paper:
            text=text[7:].strip()
        if text.startswith("/search "):
            text=text[8:].strip()
        if not text or len(text)>180 or (text.startswith("/") and text!="/status") or not key(text):
            return await self.tg.send(uid,"请发书名、/paper 论文标题或 DOI。\n/status 查看站点。")
        if time.monotonic()-self.last<1.2:
            await asyncio.sleep(1.2)
        self.last=time.monotonic()
        status=text=="/status"
        wait=await self.tg.send(uid,"正在检查站点…" if status else "正在检索「"+escape(clip(text,65))+"」…")
        mid=wait["message_id"]
        if status:
            result=render_status(*await self.engine.probes(),self.engine.last)
            return await self.tg.send(uid,result,mid)
        if not hasattr(self.engine,"catalogs"):
            self.engine.catalogs=Catalogs()
        # Each search has its own results; share only caches between queries.
        job=Engine(self.engine.client)
        job.catalogs=self.engine.catalogs
        job.cooldown=self.engine.cooldown
        self.newest=job
        async def early(files):
            if not files:
                return await self.tg.send(uid,"正在扩大搜索，检查公开网页和其他书库…",mid)
            await self.tg.send(uid,file_list(files,"其他书源仍在查询，已有按钮可以直接点。"),
                               mid,self.tickets.buttons(files))
        async def run_query():
            try:
                reply,files=await find_files(job,text,paper,early,force_web)
                if self.newest is job:
                    self.engine.last=job.last
                await self.tg.send(uid,reply,mid,self.tickets.buttons(files))
            except Exception as exc:
                print("查询处理失败",type(exc).__name__,flush=True)
                with suppress(Exception):
                    await self.tg.send(uid,"查询未完成，请稍后重试。",mid)
        if not hasattr(self,"queries"):
            self.queries=set()
        if len(self.queries)>=4:
            return await self.tg.send(uid,"正在检索四本书，请稍后重试。",mid)
        task=asyncio.create_task(run_query())
        self.queries.add(task)
        task.add_done_callback(self.queries.discard)
        await asyncio.wait([task],timeout=.35)

async def poll(bot):
    ready=False
    offset=0
    pause=2
    while True:
        try:
            updates=await bot.tg.api("getUpdates",allowed_updates=["message","callback_query"],timeout=28 if ready else 1,offset=offset,limit=10)
            if not ready:
                ready=True
                if os.environ.get("RUNTIME_DIRECTORY"):
                    (Path(os.environ["RUNTIME_DIRECTORY"])/"ready").touch()
            pause=2
            for item in updates:
                try:
                    await bot.handle(item)
                except Exception as e:
                    print("消息处理出错",type(e).__name__,flush=True)
                offset=item["update_id"]+1
        except TelegramError as e:
            if e.code in (401,404,409):
                raise
            await asyncio.sleep(max(pause,e.retry))
            pause=min(60,pause*2)
        except (httpx.HTTPError, ValueError,KeyError):
            print("Telegram 暂时无法连接，稍后重连。",flush=True)
            await asyncio.sleep(pause)
            pause=min(60,pause*2)

async def main():
    async with httpx.AsyncClient(headers={"User-Agent":UA},timeout=7) as web:
        engine=Engine(web)
        if sys.argv[1:2]==["--check"]:
            print(render_status(*await engine.probes()))
            q=" ".join(sys.argv[2:]) or "Pride and Prejudice"
            print((await find_files(engine,q))[0])
            return
        token=setting("BOT_TOKEN","token")
        if not token and (ROOT/"startup.key").is_file():
            token=(ROOT/"startup.key").read_text(encoding="utf-8").strip()
        if "--renew" in sys.argv:
            if os.environ.get("BOT_TOKEN"):
                sys.exit("请更新进程的 BOT_TOKEN 环境变量。")
            token=""
        fresh=not token
        if fresh:
            if not sys.stdin.isatty():
                sys.exit("请先设置 BOT_TOKEN，或在终端运行一次进行配对。")
            token=getpass.getpass("粘贴 BotFather 给的 Token（输入隐藏），回车验证并保存在本机：").strip()
        if not re.fullmatch(r"\d{4,15}:[A-Za-z0-9_-]{20,120}",token):
            sys.exit("Token 格式无效。重新配置 BOT_TOKEN 或移除 private/token 再启动。")
        owner=os.environ.get("OWNER_ID","").strip()
        if not owner and (ROOT/"personal.id").exists():
            owner=(ROOT/"personal.id").read_text(encoding="utf-8").strip()
            if not owner:
                sys.exit("未配置私人 ID。")
        if not owner:
            owner=setting("OWNER_ID","owner")
        if owner and not re.fullmatch(r"[1-9]\d{0,18}",owner):
            sys.exit("OWNER_ID 应为 Telegram 数字用户 ID。")
        async with httpx.AsyncClient() as transport:
            tg=Telegram(transport,token)
            me=await tg.api("getMe")
            if (await tg.api("getWebhookInfo")).get("url"):
                sys.exit("这个机器人已有 Webhook。为避免中断原服务，请用新的机器人。")
            if fresh:
                write_private("token",token)
            print("机器人已启动 @"+me["username"],flush=True)
            pin=""
            if not owner:
                pin=secrets.token_urlsafe(12)
                print(f"请本人打开配对链接并点击 Start，勿转发。重启后旧链接失效。\nhttps://t.me/{me['username']}?start={pin}",flush=True)
            state=os.environ.get("STATE_DIRECTORY","").split(":")[0]
            if os.environ.get("RUNTIME_DIRECTORY") and not state:
                sys.exit("书库持久化目录未配置。")
            directory=Path(state) if state else ROOT/"private"
            directory.mkdir(mode=0o700,exist_ok=True)
            engine.catalogs=Catalogs(directory/"catalog.sqlite3")
            worker=asyncio.create_task(Daily(engine.catalogs).run(web))
            try:
                await poll(Bot(tg,engine,int(owner or 0),pin))
            finally:
                worker.cancel()
                await asyncio.gather(worker,return_exceptions=True)
                engine.catalogs.library.close()

if __name__=="__main__":
    try:
        asyncio.run(main())
    except TelegramError as e:
        sys.exit({401:"令牌无效或已撤销。请更新 /etc/bookscout/token 后重启服务。",404:"请检查 Token。",409:"存在其他轮询实例或 Webhook，请只运行一个实例。"}.get(e.code,str(e)))
    except (httpx.HTTPError,ValueError,KeyError):
        sys.exit("无法连接 Telegram 或接口异常，请检查 HTTPS 网络。")
    except KeyboardInterrupt:
        print("已停止。")

''',
}
SERVICE='[Unit]\nDescription=BookScout private Telegram bot\nWants=network-online.target\nAfter=network-online.target\nStartLimitIntervalSec=0\n\n[Service]\nType=simple\nDynamicUser=yes\nRuntimeDirectory=bookscout\nRuntimeDirectoryMode=0700\nStateDirectory=bookscout\nStateDirectoryMode=0700\nWorkingDirectory=/opt/bookscout\nLoadCredential=token:/etc/bookscout/token\nLoadCredential=owner:/etc/bookscout/owner\nExecStart=/usr/bin/env /opt/bookscout/venv/bin/python -I -B -u /opt/bookscout/launch.py\nRestart=always\nRestartSec=20\nTimeoutStopSec=20\nUMask=0077\nPrivateTmp=yes\nPrivateDevices=yes\nNoNewPrivileges=yes\nProtectSystem=strict\nProtectHome=yes\nProtectKernelTunables=yes\nProtectKernelModules=yes\nProtectControlGroups=yes\nRestrictSUIDSGID=yes\nRestrictAddressFamilies=AF_UNIX AF_INET AF_INET6\nCapabilityBoundingSet=\nLimitCORE=0\n\n[Install]\nWantedBy=multi-user.target\n'

def ctl(action):
    cmd=["systemctl",action]
    if action!="daemon-reload":
        cmd.append("bookscout.service")
    subprocess.run(cmd,stdin=subprocess.DEVNULL,check=True,timeout=45)

def check(p):
    if p.is_symlink() or not p.is_file() or p.stat().st_uid!=0 or p.stat().st_mode & 0o022:
        raise SystemExit("文件权限或类型不符，未覆盖 "+str(p))
    return p.read_bytes()

def wait_ready():
    for _ in range(40):
        time.sleep(1)
        if READY.is_file():
            ctl("is-active")
            return
    raise RuntimeError("未确认 Telegram 轮询")

def unit_write(body):
    with tempfile.NamedTemporaryFile(dir=UNIT.parent,delete=False) as f:
        tmp=Path(f.name)
        try:
            f.write(body)
            f.flush()
            os.fchmod(f.fileno(),0o644)
            os.fsync(f.fileno())
            os.replace(tmp,UNIT)
        finally:
            tmp.unlink(missing_ok=True)
    ctl("daemon-reload")

def upgrade():
    if not ROOT.is_dir() or ROOT.is_symlink() or ROOT.stat().st_uid!=0 or ROOT.stat().st_mode & 0o022:
        raise SystemExit("没有找到预期的 BookScout 安装目录，未修改。")
    prior={}
    same=True
    for name,sha in OLD.items():
        data=check(UNIT if name=="bookscout.service" else ROOT/name)
        if name=="bookscout.service":
            old_unit=data
            if old_unit==SERVICE.encode():
                continue
            same=False
        if name in FILES:
            compile(FILES[name],name,"exec")
            prior[name]=data
            if data==FILES[name].encode("utf-8"):
                continue
            same=False
        if hashlib.sha256(data).hexdigest() not in sha:
            raise SystemExit(name+" 已有其他改动，未覆盖。")
    ctl("is-active")
    if same:
        if not READY.is_file():
            raise SystemExit("已安装 3.3，但尚未确认 Telegram 轮询，请检查服务状态。")
        print("已是 3.3，未重复安装。")
        return
    backup=Path(tempfile.mkdtemp(prefix=".backup-previous-",dir=ROOT))
    (backup/"bookscout.service").write_bytes(old_unit)
    with tempfile.TemporaryDirectory(prefix=".stage-",dir=ROOT) as tmp:
        stage=Path(tmp)
        for name,body in FILES.items():
            (backup/name).write_bytes(prior[name])
            (stage/name).write_bytes(body.encode("utf-8"))
            (stage/name).chmod(0o644)
            os.link(backup/name,stage/("old-"+name))
        print("已备份程序到 "+str(backup)+"，正在重启机器人…",flush=True)
        try:
            ctl("stop")
            if READY.exists():
                raise RuntimeError("服务未完全停止")
            for name in FILES:
                os.replace(stage/name,ROOT/name)
            if old_unit!=SERVICE.encode():
                unit_write(SERVICE.encode())
            ctl("start")
            wait_ready()
        except BaseException as exc:
            for sig in (signal.SIGINT,signal.SIGHUP,signal.SIGTERM):
                signal.signal(sig,signal.SIG_IGN)
            print("升级未通过，正在还原…",flush=True)
            for name in FILES:
                os.replace(stage/("old-"+name),ROOT/name)
            try:
                if old_unit!=SERVICE.encode():
                    unit_write(old_unit)
                ctl("restart")
                wait_ready()
            except Exception:
                raise SystemExit("已还原旧程序，仍未确认上线。请检查 sudo systemctl status bookscout")
            raise SystemExit("已恢复原程序并确认轮询。升级错误类型 "+type(exc).__name__)
    print("✅ BookScout 3.3 已连接 Telegram。每日搜库已启用，北京时间 04:00 运行。发 /daily 看进度，/library 看书库。")

def interrupted(*args):
    raise KeyboardInterrupt

def main():
    if os.geteuid()!=0:
        raise SystemExit("需要 sudo。")
    os.umask(0o022)
    signal.signal(signal.SIGHUP,interrupted)
    signal.signal(signal.SIGTERM,interrupted)
    with open(LOCK,"a") as lock:
        try:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("已经有安装或升级程序正在运行。")
        upgrade()

if __name__=="__main__":
    main()
