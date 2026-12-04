#!/usr/bin/env python3
"""解析 nginx 访问日志，按日聚合写入 traffic_daily 表。

由 cron 定时调用（建议 10 分钟一次）。脚本可重复执行：同一 (site, stat_date)
的记录会被整条覆盖，因此"今天"的数据会随运行不断刷新，不会重复累加。

用法：
    python tools/logstats.py --site hmb \\
        --log /var/log/nginx/hmbmold.access.log \\
        --db /home/hmb/data.db
"""
import argparse
import gzip
import json
import os
import re
import sqlite3
from collections import Counter
from datetime import datetime

LINE_RE = re.compile(
    r'^(?P<ip>\S+) \S+ \S+ \[(?P<ts>[^\]]+)\] "(?P<req>[^"]*)" '
    r'(?P<status>\d{3}) (?P<size>\d+|-) "(?P<ref>[^"]*)" "(?P<ua>[^"]*)"'
    r'(?: rt=(?P<rt>[\d.]+|-))?'
)

# 非真人流量：爬虫、脚本、无头浏览器、监控探针
BOT_RE = re.compile(
    r'bot|spider|crawl|slurp|scrapy|curl|wget|python-requests|python-urllib|'
    r'^python|go-http|okhttp|axios|java/|libwww|httpclient|headless|phantom|'
    r'monitoring|uptime|pingdom|zgrab|masscan|nmap|sqlmap|nikto',
    re.I,
)

# 静态资源扩展名，不计入页面浏览
STATIC_EXT = {
    '.css', '.js', '.mjs', '.map', '.png', '.jpg', '.jpeg', '.gif', '.webp',
    '.svg', '.ico', '.bmp', '.avif', '.woff', '.woff2', '.ttf', '.eot', '.otf',
    '.mp4', '.webm', '.mp3', '.pdf', '.zip', '.rar', '.txt', '.xml',
}

STATIC_PREFIX = ('/static/', '/uploads/', '/favicon')

# 漏洞扫描特征，单独计数用于安全信号
SCAN_RE = re.compile(
    r'/\.(env|git|svn|aws|ssh|DS_Store)'
    r'|/env(\?|$)'
    # 本站是 Flask，任何 php/asp/jsp 请求都只可能来自扫描器
    r'|\.(php|asp|aspx|jsp|cgi)(\?|$)'
    r'|/wp-|/wordpress|/phpmyadmin|/xmlrpc|/vendor/|/config\.'
    r'|/shell|/cgi-bin|/actuator|/server-status|/server-info|/\.ht(access|passwd)',
    re.I,
)

DDL = """
CREATE TABLE IF NOT EXISTS traffic_daily (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    site        VARCHAR(20) NOT NULL,
    stat_date   DATE NOT NULL,
    pv          INTEGER DEFAULT 0,
    page_pv     INTEGER DEFAULT 0,
    human_pv    INTEGER DEFAULT 0,
    uv          INTEGER DEFAULT 0,
    bot_req     INTEGER DEFAULT 0,
    s404        INTEGER DEFAULT 0,
    s5xx        INTEGER DEFAULT 0,
    scan_hits   INTEGER DEFAULT 0,
    avg_rt      REAL DEFAULT 0,
    top_paths   TEXT,
    top_refs    TEXT,
    updated_at  DATETIME
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_traffic_site_date ON traffic_daily (site, stat_date);
"""


def is_bot(ua):
    return not ua or ua.strip() in ('-', '') or bool(BOT_RE.search(ua))


def is_page(path):
    if not path or path == '-':
        return False
    if path.startswith(STATIC_PREFIX):
        return False
    base = path.split('?', 1)[0].lower()
    ext = os.path.splitext(base)[1]
    return ext not in STATIC_EXT


def candidate_logs(base):
    """按 logrotate 命名展开：.log, .log.1, .log.2.gz ... .log.14.gz"""
    paths = []
    if os.path.exists(base):
        paths.append(base)
    for i in range(1, 15):
        plain = '%s.%d' % (base, i)
        gz = plain + '.gz'
        if os.path.exists(plain):
            paths.append(plain)
        elif os.path.exists(gz):
            paths.append(gz)
        else:
            break
    return paths


def open_log(path):
    if path.endswith('.gz'):
        return gzip.open(path, 'rt', encoding='utf-8', errors='replace')
    return open(path, encoding='utf-8', errors='replace')


def parse(paths, site_hosts):
    days = {}
    for path in paths:
        with open_log(path) as fh:
            for line in fh:
                m = LINE_RE.match(line)
                if not m:
                    continue
                try:
                    ts = datetime.strptime(m.group('ts'), '%d/%b/%Y:%H:%M:%S %z')
                except ValueError:
                    continue
                d = ts.date().isoformat()
                rec = days.get(d)
                if rec is None:
                    rec = days[d] = {
                        'pv': 0, 'page_pv': 0, 'human_pv': 0, 'bot_req': 0,
                        's404': 0, 's5xx': 0, 'scan_hits': 0,
                        'ips': set(), 'paths': Counter(), 'refs': Counter(),
                        'rt_sum': 0.0, 'rt_n': 0,
                    }
                rec['pv'] += 1
                status = int(m.group('status'))
                if status == 404:
                    rec['s404'] += 1
                elif 500 <= status < 600:
                    rec['s5xx'] += 1

                req = m.group('req')
                parts = req.split(' ')
                method = parts[0] if parts else ''
                p = parts[1] if len(parts) > 1 else '-'

                # 漏洞探测：扫描器 UA 普遍伪装成正常浏览器，只能靠路径识别。
                # 既不算页面浏览，也不算访客。
                if SCAN_RE.search(p):
                    rec['scan_hits'] += 1
                    rec['bot_req'] += 1
                    continue

                if method not in ('GET', 'HEAD') or not is_page(p):
                    continue
                rec['page_pv'] += 1
                # 后台页面是站长自己看的，不计入访客与热门页面
                if p.startswith('/admin'):
                    continue
                if is_bot(m.group('ua')):
                    rec['bot_req'] += 1
                    continue

                rec['human_pv'] += 1
                rec['ips'].add(m.group('ip'))
                rec['paths'][p] += 1
                ref = m.group('ref')
                if ref and ref != '-' and not any(h in ref for h in site_hosts):
                    rec['refs'][ref] += 1
                rt = m.group('rt')
                if rt and rt != '-':
                    try:
                        rec['rt_sum'] += float(rt)
                        rec['rt_n'] += 1
                    except ValueError:
                        pass
    return days


def upsert(conn, site, d, rec):
    """先删后插，覆盖同一 (site, stat_date)。

    线上 SQLite 为 3.22.0，不支持 ON CONFLICT ... DO UPDATE（3.24+ 才有），
    因此用 DELETE + INSERT。两者在 main() 的同一事务内提交，不留中间态。
    """
    avg_rt = round(rec['rt_sum'] / rec['rt_n'], 4) if rec['rt_n'] else 0.0
    conn.execute('DELETE FROM traffic_daily WHERE site = ? AND stat_date = ?',
                 (site, d))
    conn.execute(
        """INSERT INTO traffic_daily
           (site, stat_date, pv, page_pv, human_pv, uv, bot_req, s404, s5xx,
            scan_hits, avg_rt, top_paths, top_refs, updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            site, d, rec['pv'], rec['page_pv'], rec['human_pv'], len(rec['ips']),
            rec['bot_req'], rec['s404'], rec['s5xx'], rec['scan_hits'], avg_rt,
            json.dumps([{'p': p, 'n': n} for p, n in rec['paths'].most_common(10)],
                       ensure_ascii=False),
            json.dumps([{'r': r, 'n': n} for r, n in rec['refs'].most_common(10)],
                       ensure_ascii=False),
            # SQLAlchemy 的 DateTime 在 SQLite 上按 '%Y-%m-%d %H:%M:%S' 解析；
            # 带 T 的 ISO 字符串会抛 ValueError，这里必须用空格分隔格式
            datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        ),
    )


def main():
    ap = argparse.ArgumentParser(description='聚合 nginx 日志到 traffic_daily')
    ap.add_argument('--site', required=True, help='站点标识，如 hmb / hanyun')
    ap.add_argument('--log', required=True, help='日志基础路径，如 /var/log/nginx/hmbmold.access.log')
    ap.add_argument('--db', required=True, help='SQLite 数据库路径')
    ap.add_argument('--host', action='append', default=[],
                    help='本站域名，用于过滤站内 Referer，可多次指定')
    args = ap.parse_args()

    paths = candidate_logs(args.log)
    if not paths:
        raise SystemExit('未找到日志文件：%s' % args.log)

    days = parse(paths, [h.lower() for h in args.host])
    conn = sqlite3.connect(args.db, timeout=30)
    conn.execute('PRAGMA busy_timeout=30000')
    conn.executescript(DDL)
    for d in sorted(days):
        upsert(conn, args.site, d, days[d])
    conn.commit()

    print('[%s] %d 个日志文件 -> %d 天：%s' % (
        args.site, len(paths), len(days), ', '.join(sorted(days))))
    for d in sorted(days)[-3:]:
        r = days[d]
        print('  %s  PV=%d 页面=%d 真人=%d UV=%d 404=%d 扫描=%d' % (
            d, r['pv'], r['page_pv'], r['human_pv'], len(r['ips']),
            r['s404'], r['scan_hits']))
    conn.close()


if __name__ == '__main__':
    main()
