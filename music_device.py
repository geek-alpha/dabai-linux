# -*- coding: utf-8 -*-
"""小智 ESP32 音乐固件（xiaozhi-esp32-music）兼容接口。

设备的 Esp32Music::Download() 只认一个固定契约：
    GET <base>/stream_pcm?song=<歌名>&artist=<歌手>  ->  200 + JSON
    {"artist": ..., "title": ..., "audio_url": ..., "lyric_url": ...}

它对下游还有三条硬约束（读 esp32_music.cc 得出）：
  1. audio_url / lyric_url 必须是「可直连、不跳转」的地址（DownloadAudioStream 只接受
     状态码 200/206，遇到 302 直接判失败）；
  2. audio_url 必须是 MP3（设备里只有 esp-libhelix-mp3，OGG/AAC 解不了）；
  3. 设备侧没有配 CA 证书包（sdkconfig.defaults* 无 MBEDTLS_CERTIFICATE_BUNDLE，
     main/ 下也没有 esp_crt_bundle_attach），HTTPS 很可能握不上手 —— 所以这里把
     上游直链降级成 http://。酷我 CDN 同一个链接 http/https 都返回 206，实测可用。

本模块只服务设备，前端仍走 /api/music/*（那是给浏览器 <audio> 用的 https 版本）。
"""
from __future__ import annotations

import base64
import hashlib
import os
import re
import time
from pathlib import Path
from urllib.parse import urlencode

import requests
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import PlainTextResponse

import music_lib

router = APIRouter()

# 设备只有 esp-libhelix-mp3：只能吃 MP3。喜马拉雅一律 m4a/AAC，进不了这条链，
# 即便搜到了也必须排除，否则选上去只能报「拿不到直链」。
_DEVICE_SOURCES = ('kuwo', 'netease', 'kugou')

# 歌词缓存目录（量小：一首一个 .lrc）
_LYRIC_DIR = Path(__file__).resolve().parent / 'data' / 'xz_lyrics'
# LRCLIB 要求 UA 能识别出应用，写个带地址的
_LRCLIB_UA = 'DabaiBattlePhoenix/1.0 (https://github.com/dabai)'

# 设备是「说一句就播」，没有二次挑选的机会，噪声必须在服务端就滤掉。
# 分两档，因为性质不同：
#   硬剔除 —— 伴奏/纯音乐：人声被抽掉了，放出来不是「听歌」；
#   软降分 —— DJ 版/翻唱/现场：确实不是原版，但至少是那首歌，没原版时它就是最优解。
# 实测教训：酷我没有周杰伦原版，搜「晴天 周杰伦」前五条全是 KTV伴奏/DJ版。
# 若只按「歌名像+歌手对」打分，噪声版被压下去后反而会选出另一首《蜗牛》。
_HARD_NOISE = re.compile(
    r'伴奏|伴唱|KTV|卡拉OK|纯音乐|铃声|试听|抢听|'
    r'instrumental|karaoke',
    re.I,
)
# 恶搞/鬼畜类：名字里仍带原歌名（「稻香 (搞笑版)」剥括号后正好是「稻香」），
# 但唱的已经不是那首歌了，与人声被抽掉的伴奏同性质 —— 硬剔除。
_MIXED_NOISE = re.compile(
    r'搞笑|恶搞|鬼畜|爆笑|魔性|整活|沙雕|相声|小品|彩铃',
    re.I,
)
_SOFT_NOISE = re.compile(
    r'DJ版|DJ|remix|混音|抖音|翻唱|cover|女声版|男声版|钢琴版|吉他版|童声|'
    r'live|现场|演唱会|串烧|改编|片段',
    re.I,
)
# 歌名归一化：剥掉 (KTV版伴奏)/(Live)/【xxx】这类后缀再比，否则「晴天」永远对不上
# 「晴天 (DJ版)」，只能靠 substring 混过去。
_BRACKETED = re.compile(r'[\(（\[【].*?[\)）\]】]')
# 括号里常写的是版本/场合说明而非歌手名（「（2024嘉年华...福州站）」）
_NOT_ARTIST = re.compile(
    r'演唱会|巡回|嘉年华|现场|音乐节|live|remix|伴奏|纯音乐|片段|版$|版\s|'
    r'主题曲|插曲|片头曲|片尾曲|剧集|动画|电影|电视剧|专辑',
    re.I,
)

_DEVICE_TOKEN = (os.environ.get('DABAI_XZ_TOKEN') or '').strip()

# 网易云限流闸门：两次搜索之间至少间隔这么多秒（进程内全局）
_last_nt_at = 0.0


def _check_token(request: Request) -> None:
    """可选设备令牌：设了 DABAI_XZ_TOKEN 才校验。

    局域网访问本来就绕过了会话中间件（server.py 的 _is_public_request 只认 CF 头），
    所以默认不设令牌即可用；一旦把端口暴露到公网，务必设它。
    """
    if not _DEVICE_TOKEN:
        return
    got = (request.headers.get('X-Device-Token')
           or request.query_params.get('token') or '')
    if got != _DEVICE_TOKEN:
        raise HTTPException(401, '设备令牌无效')



def _to_http(url: str) -> str:
    """https:// -> http://：设备大概率没有 CA 证书包。"""
    if url and url.startswith('https://'):
        return 'http://' + url[len('https://'):]
    return url


def _kw_resolve_mp3(sid: str):
    """酷我直链，MP3 优先。

    music_lib.kw_resolve 是 OGG 优先（浏览器能放，设备放不了），这里不能复用它。
    """
    for tmpl in (
            'http://antiserver.kuwo.cn/anti.s?type=convert_url3&rid=MUSIC_{rid}&format=mp3&response=url',
            'http://antiserver.kuwo.cn/anti.s?type=convert_url&rid=MUSIC_{rid}&format=mp3&response=url',
            'http://antiserver.kuwo.cn/anti.s?type=convert_url3&rid=MUSIC_{rid}&format=aac&response=url'):
        try:
            r = requests.get(tmpl.format(rid=sid), headers=music_lib._KW_HEADERS,
                             timeout=(5, 15))
            t = r.text.strip().strip('"').strip("'")
            if t.startswith('http'):
                return t
        except Exception:
            continue
    return None


def _norm(s: str) -> str:
    s = _BRACKETED.sub('', s or '')
    return re.sub(r'\s+', '', s).lower()


def _score(song: dict, name: str, artist: str) -> int:
    """返回 None 表示这首歌与点播意图无关，不该参与比较。"""
    sname = song.get('name') or ''
    sart = song.get('artists') or ''
    if _HARD_NOISE.search(sname) or _MIXED_NOISE.search(sname):
        return None
    a, b = _norm(sname), _norm(name)
    if not b:
        rel = 0
    elif a == b:
        rel = 10
    elif b in a or a in b:
        rel = 5
    else:
        return None  # 名字都对不上（比如搜晴天却给出《蜗牛》），直接淘汰
    s = rel
    # 时长闸门：设备是「说一句就播」，挑错版本用户只能再喊一遍。
    # 「稻香(搞笑版)」只有 10 秒，铃声/片段/试听版同理 —— 名字匹配度再高也不是一首歌。
    # 扣 12 分而非 return None：库里若只有短版本，放短的也好过 404。
    dur = song.get('duration') or 0
    if 0 < dur < 45:
        s -= 12
    if _SOFT_NOISE.search(sname):
        s -= 4
    if artist and artist.strip() and artist.strip() in sart:
        s += 6
    if song.get('vip'):
        s -= 3
    if song.get('source') in ('kuwo', 'kugou'):
        s += 1  # 酷我/酷狗能稳定拿到 MP3 直链，设备只认这个
    return s


def _pick(name: str, artist: str, limit: int = 12):
    kw = f'{name} {artist}'.strip() if artist else name
    songs = [s for s in music_lib.search_all(kw, limit) if s.get('source') in _DEVICE_SOURCES]
    if not songs and artist:
        songs = [s for s in music_lib.search_all(name, limit) if s.get('source') in _DEVICE_SOURCES]
    scored = [(sc, sg) for sg in songs
              for sc in (_score(sg, name, artist),) if sc is not None]
    if not scored:
        return None
    scored.sort(key=lambda x: x[0], reverse=True)
    return scored[0][1]


def _resolve_audio(source: str, sid: str):
    if source == 'kuwo':
        return _to_http(_kw_resolve_mp3(sid))
    return _to_http(music_lib.resolve(source, sid))


@router.get('/api/music/xz/song')
def xz_song(request: Request, song: str = '', artist: str = '',
            name: str = '', kw: str = ''):
    """设备契约接口。song/name/kw 任一都当歌名，兼容不同 plist 命名。"""
    _check_token(request)
    want = (song or name or kw or '').strip()
    if not want:
        raise HTTPException(400, '缺少歌名')
    artist = (artist or '').strip()

    best = _pick(want, artist)
    if not best:
        raise HTTPException(404, f'没搜到「{want}」')

    audio = _resolve_audio(best['source'], best['id'])
    if not audio:
        # 首选项拿不到直链（VIP/版权）时，退而求其次换下一首非噪声结果
        for cand in [c for c in music_lib.search_all(want, 12)
                     if c['source'] in _DEVICE_SOURCES][:6]:
            if cand['id'] == best['id'] or _score(cand, want, artist) is None:
                continue
            audio = _resolve_audio(cand['source'], cand['id'])
            if audio:
                best = cand
                break
    if not audio:
        raise HTTPException(502, '拿不到播放直链（可能 VIP/版权受限）')

    base = _to_http(str(request.base_url).rstrip('/'))
    # 把 tit/art 一并带给歌词接口：酷我的歌词接口已失效（m.kuwo.cn/newh5/singlesonginfo
    # 现在回 404），只能拿歌名+歌手去网易云/LRCLIB 反向找歌词。
    q = {'source': best['source'], 'id': best['id'],
         'title': best.get('name') or want, 'artist': best.get('artists') or ''}
    if _DEVICE_TOKEN:
        q['token'] = _DEVICE_TOKEN
    lyric_url = f"{base}/api/music/xz/lyric?{urlencode(q)}"
    return {
        'artist': best.get('artists') or '',
        'title': best.get('name') or want,
        'audio_url': audio,
        'lyric_url': lyric_url,
        'source': best['source'],
        'id': best['id'],
        'duration': best.get('duration') or 0,
    }


@router.get('/api/music/xz/lyric')
def xz_lyric(request: Request, source: str = '', id: str = '',
             title: str = '', artist: str = ''):
    """LRC 纯文本。设备 ParseLyrics 自己解析 [mm:ss.xx] 行。

    三级回退（实测：酷我官方歌词接口已死，命中率 0）：
      1. 原曲源自己的歌词接口（网易云有效）；
      2. 拿歌名+歌手去网易云搜一首，再取它的歌词（覆盖面最广，简体）；
      3. LRCLIB 公共库（兜底，可能拿到繁体/翻译版）。
    都拿不到就返回空体 —— 设备那端只是不显示歌词，不该连坐播放。
    """
    _check_token(request)
    source = (source or '').strip().lower()
    sid = (id or '').strip()
    title = (title or '').strip()
    artist = (artist or '').strip()

    # 招回顺序（实测得出）：
    #   酷狗 —— 首条就是原唱，周杰伦/陈奕迅这种也是一次到位；
    #   网易云搜索 —— 备用，端点是 /api/search/get（/api/search/get/web 会被 405 限流）；
    #   LRCLIB —— 本机直连超时，基本只当最后兵。
    # 酷我的歌词接口（kw_lyric / newlyric.lrc）已经全部失效，不再调用。
    text = ''
    cache = _cache_path(source, sid, title) if (sid or title) else None
    if cache:
        text = _cache_get(cache)
    if not text and sid and source == 'netease':
        text = (music_lib.nt_lyric(sid) or {}).get('lyric') or ''
    if not text and title:
        text = _lyric_from_kugou(title, artist)
    if not text and title:
        text = _lyric_by_search(title, artist)
    if not text and title:
        text = _lyric_from_lrclib(title, artist)
    if text and cache:
        _cache_put(cache, text)
    return PlainTextResponse(text, media_type='text/plain; charset=utf-8')


def _clean_name(s: str) -> str:
    """剥掉括号后缀但保留大小写/空格敏感度，专供搜索关键词用。

    不能拿 _norm 当搜索词：它 lower + 去空格，英文歌名会被搜烂。
    但中文之间的空格得去掉——酷我返回的「稻 香」直接拿去搜是 0 结果。
    """
    s = _BRACKETED.sub('', s or '')
    s = re.sub(r'(?<=[\u4e00-\u9fff\u3400-\u4dbf])[\s\u00a0]+(?=[\u4e00-\u9fff\u3400-\u4dbf])', '', s)
    return re.sub(r'[\s\u00a0]+', ' ', s).strip()


def _artist_of(it: dict) -> str:
    """网易云搜索结果里的歌手拼接串（多歌手用 / 连）。"""
    return '/'.join((a.get('name') or '') for a in (it.get('artists') or []))


def _bracket_text(s: str) -> str:
    """把括号里的文字拼成一个串，当「原唱线索」用。

    酷我搜「晴天 周杰伦」回的翻唱版名字是「晴天（周杰伦）」——括号里那句才是
    我们要的人。拿它到候选里比对歌手，比歌手字段（常是翻唱马甲）可靠得多。
    """
    return ' '.join(_BRACKETED.findall(s or ''))


def _hint_artist(title: str) -> str:
    """从歌名括号里抽出原唱歌手。

    「晴天（周杰伦）」-> 周杰伦；「孤勇者 (cover: 陈奕迅)」-> 陈奕迅。
    拿不到就返回空串（「（堵桥版）」这种不是人名的也当没有，不做假匹配）。
    """
    raw = _bracket_text(title)
    if not raw:
        return ''
    s = re.sub(r'[\(\)（）\[\]【】\u00a0]', ' ', raw)
    s = re.sub(r'(cover|翻唱|原唱|演唱|feat\.?|ft\.?)', ' ', s, flags=re.I)
    s = re.sub(r'[\s:：/、\d]+', ' ', s).strip()
    # 只认「看着像人名」的：长度 2~12、没数字，且不是「演唱会/现场/版」这类描述词。
    # 「（2024嘉年华世界巡回演唱会福州站）」拿去做关键词是纯浪费，
    # 而且多打几轮就把酷狗打到限流（实测七里香就是这么丢词的）。
    if not (2 <= len(s) <= 12) or re.search(r'\d', s) or _NOT_ARTIST.search(s):
        return ''
    return s


def _kg_search(kw: str, n: int = 6):
    """酷狗搜索。实测 mobilecdn 这个域名直连可用，且首条常就是原唱。"""
    try:
        r = requests.get('http://mobilecdn.kugou.com/api/v3/search/song',
                         params={'keyword': kw, 'page': 1, 'pagesize': n,
                                 'showtype': 1},
                         headers={'User-Agent': music_lib.UA}, timeout=(4, 12))
        r.encoding = 'utf-8'
        return ((r.json().get('data') or {}).get('info') or [])
    except Exception:
        return []


def _kg_lyric_by_hash(hash_: str, duration) -> str:
    """hash -> krcs 换 id/accesskey -> download 拿 base64 LRC。"""
    if not hash_:
        return ''
    try:
        r = requests.get('http://krcs.kugou.com/search',
                         params={'ver': 1, 'man': 'yes', 'client': 'mobi',
                                 'keyword': '', 'duration': duration,
                                 'hash': hash_},
                         headers={'User-Agent': music_lib.UA}, timeout=(4, 12))
        cands = (r.json().get('candidates') or [])
    except Exception:
        return ''
    for c in cands[:2]:
        if not c.get('id'):
            continue
        try:
            r2 = requests.get('http://lyrics.kugou.com/download',
                              params={'ver': 1, 'client': 'pc', 'id': c['id'],
                                      'accesskey': c.get('accesskey'),
                                      'fmt': 'lrc', 'charset': 'utf8'},
                              headers={'User-Agent': music_lib.UA},
                              timeout=(4, 12))
            content = (r2.json() or {}).get('content') or ''
        except Exception:
            continue
        if not content:
            continue
        try:
            return _clean_lrc(base64.b64decode(content).decode('utf-8', 'ignore'))
        except Exception:
            continue
    return ''


def _clean_lrc(text: str) -> str:
    """剥掉酷狗附带的非标准标签与 0 秒标题行。

    设备 ParseLyrics 只认「冒号左边是数字」的时间戳，[hash:]/[qq:]/[manualoffset:]
    它自己会跳；但「[00:00.00]周杰伦 - 稻香」有合法时间戳，会被当成歌词显示出来。
    """
    text = (text or '').lstrip('\ufeff')
    out = []
    for line in text.splitlines():
        s = line.strip()
        if not s:
            continue
        if re.match(r'^\[(hash|qq|id|offset|manualoffset|total|sign|kana):', s, re.I):
            continue
        # 0 秒处的「歌手 - 歌名」标题行不算歌词
        if re.match(r'^\[00:0[0-2](\.\d+)?\][^\[]*\s-\s', s) and '：' not in s:
            continue
        out.append(s)
    return '\n'.join(out)


_PLACEHOLDER = re.compile(r'酷狗音乐|就是歌多|kugou', re.I)


def _is_real_lyric(text: str) -> bool:
    """过滤酷狗的占位词（没有真歌词时它回「[00:00.92]酷狗音乐  就是歌多」）。

    只看有内容的行数：真歌词至少 3 行正文；全是广告语的就当没拿到，继续下一首候选。
    """
    body = [re.sub(r'^\[[^\]]*\]', '', l).strip() for l in (text or '').splitlines()]
    body = [l for l in body if l]
    if len(body) < 3:
        return False
    if all(_PLACEHOLDER.search(l) for l in body):
        return False
    return True


def _lyric_from_kugou(title: str, artist: str) -> str:
    """酷狗取词（主力）：它没把原唱从搜索里降权，周杰伦这种也能拿到原版词。

    网易云搜索把周杰伦原版隐藏了（搜 30 条全是翻唱），图片网歌词接口虽然好好的，
    但拿不到原版 id 就没用；酷狗搜索首条就是原唱，所以排在第一位。
    """
    clean = _clean_name(title)
    target = _norm(clean) or _norm(title)
    who = _hint_artist(title) or artist
    keys = [k for k in (f'{clean} {who}'.strip(), clean) if k]

    for kw in dict.fromkeys(keys):
        infos = _kg_search(kw, 6)
        if not infos:
            continue
        cands = []
        for it in infos:
            iname = _norm(it.get('songname') or '')
            if not iname or not target:
                continue
            if not (iname == target or target in iname or iname in target):
                continue
            if _HARD_NOISE.search(it.get('songname') or ''):
                continue
            cands.append(it)
        # 歌手对得上括号里那句的排前面（「七里香 周杰伦」要周杰伦本人版，不要翻唱）
        cands.sort(key=lambda it: 0 if (who and who in (it.get('singername') or '')) else 1)
        for it in cands[:3]:
            text = _kg_lyric_by_hash(it.get('hash'), it.get('duration'))
            if _is_real_lyric(text):
                return text
    return ''


def _nt_search_alt(kw: str, n: int = 10) -> dict:
    """网易云备用搜索端点。返回 {'ok': bool, 'songs': [...]}。

    music_lib.nt_search 走的是 /api/search/get/web，该端点对同 IP 高频请求直接
    回 code=405「操作频繁」（实测连发几次就中）。/api/search/get 同结构但不限。
    ok=False 表示被限/请求失败，ok=True 而 songs 空才是真的没这首歌。
    """
    try:
        r = requests.get('https://music.163.com/api/search/get',
                         params={'s': kw, 'type': 1, 'offset': 0, 'limit': n},
                         headers={**music_lib._NT_HDR, 'User-Agent': music_lib.UA},
                         timeout=(5, 12))
        r.encoding = 'utf-8'
        d = r.json()
    except Exception:
        return {'ok': False, 'songs': []}
    result = d.get('result') or {}
    if not isinstance(result, dict) or 'songs' not in result:
        return {'ok': False, 'songs': []}
    return {'ok': True, 'songs': result.get('songs') or []}


def _lyric_by_search(title: str, artist: str) -> str:
    """用歌名+歌手去网易云搜，取第一条能拿到歌词的。

    关键词顺序有讲究（实测）：酷我给回来的歌手常是翻唱马甲（「晴天（周杰伦）」
    的歌手是「青崖」），拼进关键词直接搜出《西关小姐》；而带后缀的原名
    「稻 香（堵桥版） 沐云轩」songCount=0。所以干净歌名单独搜一档兜着。

    网易云连发会回 code=405 限流（表现为 result 整个缺失），与「真没搜到」
    （回 songCount=0）必须分开：前者退避重试，后者换词。
    """
    clean = _clean_name(title)
    target = _norm(clean) or _norm(title)
    hint = _hint_artist(title)
    # 只用干净歌名搜：带后缀的原名（「稻 香（堵桥版）」）网易云直接回 songCount=0，
    # 「歌手字段」又常是翻唱马甲。歌手约束改在候选排序里做，少打几次就少撞限流。
    keys = [k for k in (clean, title.strip()) if k and k != '']
    keys = list(dict.fromkeys(keys))

    global _last_nt_at
    for kw in keys:
        for attempt in (0, 1):
            gap = time.time() - _last_nt_at
            if gap < 0.8:
                time.sleep(0.8 - gap)
            _last_nt_at = time.time()
            try:
                result = _nt_search_alt(kw, 10)
            except Exception:
                result = {'ok': False, 'songs': []}
            songs = (result or {}).get('songs') or []
            if songs:
                cands = []
                for it in songs[:10]:
                    # 必须校验「这首就是那首」：只看有没有词会把《西关小姐》的
                    # 词当成《晴天》（搜 “晴天 青崖” 首条就是它），宁缺毋滥。
                    iname = _norm(it.get('name') or '')
                    if not iname or not target:
                        continue
                    if not (iname == target or target in iname or iname in target):
                        continue
                    if _HARD_NOISE.search(it.get('name') or ''):
                        continue
                    sid = str(it.get('id') or '')
                    if sid:
                        cands.append((sid, _artist_of(it)))
                # 歌手出现在原名括号里的排前面：「晴天（周杰伦）」要的是周杰伦那版，
                # 不是《晴天(深情版)》——两首同名不同歌。
                cands.sort(key=lambda c: 0 if (hint and c[1] and c[1] in hint) else 1)
                for sid, _ in cands:
                    t = (music_lib.nt_lyric(sid) or {}).get('lyric') or ''
                    if t.strip():
                        return t
                break  # 搜到但整页没一首对得上/没词，换下一个kw
            if result.get('ok'):
                break  # 搜索成功但确实没有这首歌
            if attempt == 0:
                time.sleep(2.0)  # 限流：退避后再试同一关键词
    return ''


def _lyric_from_lrclib(title: str, artist: str) -> str:
    """LRCLIB 公共歌词库（无需 key，要求带 UA）。实测从本机会偶发超时，只当兜底。

    同样只用剥过括号的干净歌名：LRCLIB 是精确匹配库，带「（堵桥版）」必空。
    """
    for track in (_clean_name(title), title.strip()):
        if not track:
            continue
        try:
            r = requests.get('https://lrclib.net/api/get',
                             params={'track_name': track, 'artist_name': artist},
                             headers={'User-Agent': _LRCLIB_UA}, timeout=(5, 8))
            if r.status_code != 200:
                continue
            d = r.json() or {}
            text = d.get('syncedLyrics') or d.get('plainLyrics') or ''
            if text.strip():
                return text
        except Exception:
            continue
    return ''


def _cache_path(source: str, sid: str, title: str) -> Path:
    """歌词磁盘缓存：网易云会限流，重听同一首不该再打一次接口。"""
    raw = f'{source}:{sid}:{_norm(title)}'
    return _LYRIC_DIR / (hashlib.md5(raw.encode('utf-8')).hexdigest() + '.lrc')


def _cache_get(path: Path) -> str:
    try:
        return path.read_text(encoding='utf-8') if path.is_file() else ''
    except OSError:
        return ''


def _cache_put(path: Path, text: str) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
    except OSError:
        pass



@router.get('/api/music/xz/search')
def xz_search(request: Request, kw: str = '', limit: int = 8):
    """给云端 LLM 选歌用：返回带序号的候选（设备 play_song 之外还能扩展）。"""
    _check_token(request)
    kw = (kw or '').strip()
    if not kw:
        raise HTTPException(400, '缺少 kw')
    songs = music_lib.search_all(kw, max(1, min(int(limit), 20)))
    return {'results': [
        {'index': i, 'source': s['source'], 'id': s['id'], 'name': s['name'],
         'artists': s.get('artists') or '', 'duration': s.get('duration') or 0,
         'noise': bool(_HARD_NOISE.search(s.get('name') or ''))}
        for i, s in enumerate(songs, 1)
    ]}
