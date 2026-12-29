#!/usr/bin/env python3
"""BookScout 2.1 -> 2.2 in-place upgrade. Does not read or replace credentials."""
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
OLD={'bot.py': '3d5acc78cdcb88da9430c537fb9cbf0e52025c3b431dfaf8281e568f782c6748', 'sources.py': 'cabd4668c065c947f2929153fcff231957a46485eef1f134727a20cb14be6c82', 'downloads.py': '0eeb813060b6086f734aa96e66a458ecace19cfff1838cfeeea63289824b3dfb', 'launch.py': '64d8c1ec180dea954e4ff0672abbe99889f60a13f3c715133cae9e8924a4a8d3', 'requirements.txt': 'c85a5e1a69fa026d591a5f1aa9a1b617eebd345fa1ca30750172e0bffbd69c8d', 'bookscout.service': '3c46af32c8b0736f33f8791f6052bb21c498740256bf70c4bb6c7c82062b66dd'}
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
D = "豆瓣阅读 · 会员或购买（预存链接）"
G, I, V, B = "Google 图书", "Apple Books", "中文维基文库", "Open Library 借阅页"
HOME.update({G:"https://books.google.com", I:"https://books.apple.com", V:"https://zh.wikisource.org", B:HOME[O]})
SLUM = "https://open-slum.org/"
DOI = re.compile(r"10\.\d{4,9}/[^\s?#]+", re.I)
UA = "BookScoutBot/2.2 (personal bibliographic search)"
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
    "說":"说","華":"华","吶":"呐","論":"论","萬":"万","燈":"灯","風":"风","雲":"云","實":"实","著":"着"})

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
        # Curated edition mapping for romanized catalogue records. Never a live availability claim.
        rows={}
        if key(q)==key("围城") and author_ok(author,"钱锺书"):
            edition=Book("围城","钱锺书","1989",HOME[O]+"/books/OL22901680M/Wei_cheng")
            rows[B]=Reply([edition],"已收录的版本链接")
            rows[D]=Reply([Book("围城","钱钟书","2017","https://read.douban.com/ebook/472348229/")],"已收录的版本链接")
        rows.update(zip(names,values))
        return rows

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
from sources import A, G, Z, W, L, HOME, page, author_ok, as_doi, clean, key, read, score, Stop, guard

MAX_BYTES = 49_000_000
SHELF = Path(__file__).resolve().parent / "shelf"
FORMATS = {"epub":"application/epub+zip", "pdf":"application/pdf", "txt":"text/plain"}
MIRRORS = ("https://mirrors.xmission.com/gutenberg/cache/epub/",
           "https://www.ibiblio.org/pub/docs/books/gutenberg/cache/epub/")
# Verified title aliases for common simplified Chinese queries.
CLASSICS = {
    51828: ("聊齋志異", "蒲松龄", "聊斋志异"),
    24226: ("史記", "司马迁", "史记"),
    27166: ("吶喊", "鲁迅", "呐喊"),
    25332: ("阿Ｑ正傳", "鲁迅", "阿Q正传"),
    25423: ("狂人日記", "鲁迅", "狂人日记"),
    24042: ("徬徨", "鲁迅", "彷徨"),
    24264: ("紅樓夢", "曹雪芹", "红楼梦"),
    23962: ("西遊記", "吴承恩", "西游记"),
    23950: ("三國志演義", "罗贯中", "三国演义", "三國演義", "三国志演义"),
    23863: ("水滸傳", "施耐庵", "水浒传"),
    23839: ("論語", "孔子", "论语"),
    23864: ("孫子兵法", "孙武", "孙子兵法"),
    1342: ("Pride and Prejudice", "Jane Austen", "傲慢与偏见", "傲慢與偏見"),
}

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

    @property
    def filename(self):
        t=re.sub(r'[\x00-\x1f\\/:*?"<>|\u202a-\u202e\u2066-\u2069]',"_",self.title)
        return (t.strip(" .")[:52] or "Book")+"."+self.fmt


# A pinned, independently verified edition, separate from the three live sites.
BOOK_REF="8c61c79b9c387fcfd296acddeb134a841fa77e28"
BOOK_PATH=quote("围城(钱钟书).pdf",safe="")
BOOK_URLS=(
    f"https://raw.githubusercontent.com/tuian/Books-2/{BOOK_REF}/{BOOK_PATH}",
    f"https://api.github.com/repos/tuian/Books-2/contents/{BOOK_PATH}?ref={BOOK_REF}",
)
BOOK_SHA="11989a63e5d57ade44fd67a184d5ade04b076f6f5709a4d0d20b4514d303d769"
PINNED=File("围城","GitHub 备用","pdf",BOOK_URLS[0],
    f"https://github.com/tuian/Books-2/blob/{BOOK_REF}/{BOOK_PATH}","钱锺书",2074057)
REMOTE=(Z,W,L)
DETAIL_PATH={
    Z:r"/book/[^/]+", W:r"/(?:book|md5)/[^/]+",
    L:r"/(?:edition\.php|edition/|book/|fiction/|ads\.php|file\.php)",
}

def pinned(q,author):
    return key(q)==key(PINNED.title) and author_ok(author,PINNED.author)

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

async def get_pinned(client,fp):
    why="备用文件暂时无法访问"
    for url in BOOK_URLS:
        fp.seek(0)
        fp.truncate()
        try:
            await asyncio.wait_for(fetch(client,url,PINNED,fp),25)
            validate(PINNED,fp)
            digest=hashlib.sha256()
            while block:=fp.read(65536):
                digest.update(block)
            if digest.hexdigest()!=BOOK_SHA:
                raise Stop("备用版文件校验不符，未发送")
            fp.seek(0)
            return
        except Stop as exc:
            why=str(exc)
        except (httpx.HTTPError,asyncio.TimeoutError):
            why="备用文件连接失败或超时"
    raise Stop(why)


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
    for number,(title,author,*variants) in CLASSICS.items():
        if key(q) in {key(v) for v in [title,*variants]}:
            return gutenberg(number,title,author,"英文" if number==1342 else "中文",["epub","txt"])
    data=json.loads(await read(client,"https://gutendex.com/books/",
                                {"search":q,"copyright":"false","mime_type":"application/epub"}))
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
            if f==PINNED:
                label="⬇ 围城 · PDF · 228 页 · GitHub 备用"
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
    if source==PINNED.source:
        return url in BOOK_URLS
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
        if not trusted(url,entry.source):
            raise Stop("跳转地址未经许可")
        headers={"Accept-Encoding":"identity"}
        if url==BOOK_URLS[1]:
            headers["Accept"]="application/vnd.github.raw+json"
        async with client.stream("GET",url,follow_redirects=False,timeout=25,headers=headers) as r:
            if r.is_redirect:
                url=urljoin(url,r.headers.get("location",""))
                continue
            if r.status_code!=200:
                raise Stop("文件暂不可取，HTTP "+str(r.status_code))
            mime=r.headers.get("content-type","").split(";")[0].lower().strip()
            if entry==PINNED and mime in ("application/vnd.github.raw+json","text/plain"):
                mime=FORMATS["pdf"]
            if mime not in {FORMATS[entry.fmt],"application/octet-stream","application/zip",
                            "binary/octet-stream","application/x-epub+zip","application/x-pdf",""}:
                raise Stop("来源没有返回预期的电子书格式")
            length=int(r.headers.get("content-length") or 0)
            if entry==PINNED and length and length!=entry.size:
                raise Stop("备用文件长度不符")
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
    if entry==PINNED:
        await get_pinned(client,fp)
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

''',
'bot.py':r'''"""Telegram private chat entry point. Python >= 3.10."""
import asyncio
import getpass
import tempfile
from contextlib import suppress
from downloads import PINNED, pinned, remote_files, Tickets, available, gutendex, prepare, FORMATS, guard, Stop
import os
from pathlib import Path
import re
import secrets
import sys
import time
from html import escape

import httpx
from sources import Engine, Z,W,L,S,A,O,C,SLUM,HOME,UA, clean,key,search_url,as_doi,split_query,score,B,G,V,I,D

ROOT=Path(__file__).resolve().parent
STATE=Path(os.environ.get("CREDENTIALS_DIRECTORY",ROOT/"private"))
INTRO=("📚 BookScout 2.2 · 直接发书名，例如 围城\n"
       "指定作者可发《围城》钱锺书 或 围城 | 钱钟书\n"
       "发送 围城，点 PDF 按钮。GitHub 备用版在发送前会核对文件。\n"
       "借阅页需到网站办理，书目或商店链接不代表有文件。\n\n"
       "/paper 论文标题 或直接发 DOI\n/status 上次检索详情及站点检查\n/help 使用说明\n"
       "书名会发往外部目录，包括 Google、Apple 和中文维基文库。作者在本机筛选。")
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
    labels={B:"Open Library 借阅页（预存链接，余量未查）",V:"中文维基文库 · 在线读",I:"Apple Books · 商店"}
    def priority(pair):
        b,links=pair
        return B in links,D in links,V in links,score(q,b.title),bool(b.author),len(links)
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
            rows.append(f"{i}. {name}{author} · {f.fmt.upper()} · {f.source}")
        rows.append("按钮 30 分钟内有效，点选后下载并检查文件。")
    else:
        rows=["这次没找到能直接发到 Telegram 的文件。"]
    if note:
        rows.append(escape(note))
    return "\n".join(rows)

async def find_files(engine,text,paper=False):
    if paper or as_doi(text):
        return render(text,*await engine.search(text,paper=True))+"\n\n/status 查看检索详情",[]
    q,author=split_query(text)
    if not key(q) or (author and not key(author)):
        return "请发书名，或 书名 | 作者。",[]
    rows,gut=await asyncio.gather(engine.books(q,author),guard(gutendex(engine.client,q),6))
    engine.last["古腾堡"]=gut if isinstance(gut,str) else ("有候选" if gut else "未检出")
    files=[PINNED] if pinned(q,author) else []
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
    files.extend(previous[:1]+links+previous[1:])
    files=files[:8]
    body=file_list(files,"")
    if not files or any(r.items for r in rows.values()):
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
        paper=text.startswith("/paper ")
        if paper:
            text=text[7:].strip()
        if text.startswith("/search "):
            text=text[8:].strip()
        if not text or len(text)>180 or (text.startswith("/") and text!="/status") or not key(text):
            return await self.tg.send(uid,"请发书名、/paper 论文标题或 DOI。\n/status 查看站点。")
        if self.background and not self.background.done():
            return await self.tg.send(uid,"上次检索仍在进行，已有的下载按钮可以直接点。")
        if time.monotonic()-self.last<1.2:
            await asyncio.sleep(1.2)
        self.last=time.monotonic()
        status=text=="/status"
        if not paper and not status and pinned(*split_query(text)):
            wait=await self.tg.send(uid,"📕 <b>围城</b> · 钱锺书 · PDF · 228 页\n可直接点击下方按钮，其他书源还在查询。",
                                    keyboard=self.tickets.buttons([PINNED]))
            async def more():
                try:
                    reply,files=await find_files(self.engine,text)
                    await self.tg.send(uid,reply,wait["message_id"],self.tickets.buttons(files))
                except Exception as exc:
                    print("其他书源更新失败",type(exc).__name__,flush=True)
                    with suppress(Exception):
                        await self.tg.send(uid,file_list([PINNED],"其他书源查询失败。"),
                                           wait["message_id"],self.tickets.buttons([PINNED]))
            self.background=asyncio.create_task(more())
            return
        wait=await self.tg.send(uid,"正在检查站点…" if status else "正在检索「"+escape(clip(text,65))+"」…")
        keyboard=None
        try:
            if status:
                reply=render_status(*await self.engine.probes(),self.engine.last)
            else:
                reply,files=await find_files(self.engine,text,paper)
                keyboard=self.tickets.buttons(files)
        except Exception as e:
            print("查询处理失败",type(e).__name__,flush=True)
            reply="查询处理失败，请稍后重试。"
        return await self.tg.send(uid,reply,wait["message_id"],keyboard)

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
            await poll(Bot(tg,engine,int(owner or 0),pin))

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

def ctl(action):
    subprocess.run(["systemctl",action,"bookscout.service"],stdin=subprocess.DEVNULL,check=True,timeout=45)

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

def upgrade():
    if not ROOT.is_dir() or ROOT.is_symlink() or ROOT.stat().st_uid!=0 or ROOT.stat().st_mode & 0o022:
        raise SystemExit("没有找到预期的 BookScout 安装目录，未修改。")
    prior={}
    same=True
    for name,sha in OLD.items():
        data=check(UNIT if name=="bookscout.service" else ROOT/name)
        if name in FILES:
            compile(FILES[name],name,"exec")
            prior[name]=data
            if data==FILES[name].encode("utf-8"):
                continue
            same=False
        if hashlib.sha256(data).hexdigest()!=sha:
            raise SystemExit(name+" 已有其他改动，未覆盖。")
    ctl("is-active")
    if same:
        if not READY.is_file():
            raise SystemExit("已安装 2.2，但尚未确认 Telegram 轮询，请检查服务状态。")
        print("已是 2.2，未重复安装。")
        return
    backup=Path(tempfile.mkdtemp(prefix=".backup-2.1-",dir=ROOT))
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
            ctl("start")
            wait_ready()
        except BaseException as exc:
            for sig in (signal.SIGINT,signal.SIGHUP,signal.SIGTERM):
                signal.signal(sig,signal.SIG_IGN)
            print("升级未通过，正在还原…",flush=True)
            for name in FILES:
                os.replace(stage/("old-"+name),ROOT/name)
            try:
                ctl("restart")
                wait_ready()
            except Exception:
                raise SystemExit("已还原旧程序，仍未确认上线。请检查 sudo systemctl status bookscout")
            raise SystemExit("已恢复原程序并确认轮询。升级错误类型 "+type(exc).__name__)
    print("✅ BookScout 2.2 已连接 Telegram。发送 围城，点击 PDF 按钮。")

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
