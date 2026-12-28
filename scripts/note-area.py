#!/usr/bin/env python3
"""
Role: inbox 노트에 Obsidian 에서 모아 보기 위한 속성 area(업무 분야)·aliases(한국어 제목)를 채운다
Key Features: 엔티티→분야 표로 결정적 분류(LLM 0), 사람이 정한 분류(--manual) 우선, 빈 칸만 채움, 기본은 미리 보기
Dependencies: python3(stdlib), raw/inbox/*.md
Notes:
  - 본문과 기존 속성은 건드리지 않는다. frontmatter 맨 위에 줄만 더한다. 이미 있는 area·aliases 는 덮지 않는다.
  - 소환 훅과 색인은 이 두 칸을 읽지 않는다. 보기 전용이다.
  - 새 노트는 캡처 훅(hooks/note_writer.py 의 write_note)이 note_props() 를, 정본화(canonicalize.py)가 decide() 를 불러 채운다.
    그래서 이 스크립트는 남은 것을 손으로 채울 때만 돌린다. 이름과 인자를 바꾸면 두 곳이 조용히 빈칸으로 돈다.
  - 분야 값을 바꾸려면 AREAS 와 표를 고치고, 노트의 area 줄을 지운 뒤 다시 돌린다.
사용: python3 scripts/note-area.py [--manual 분류.tsv] [--left 남은목록.tsv] [--apply]
"""
import argparse
import collections
import glob
import json
import os
import re
import sys
import unicodedata

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from kit_paths import WIKI  # noqa: E402
import oscompat  # noqa: E402
INBOX = os.path.join(WIKI, "raw", "inbox")

# 분야 → 그 분야로 보는 엔티티. 노트의 entities 표기 그대로 적는다(갈린 표기도 함께)
AREAS = {
    "광고·매체": """meta-ads meta-ad-library meta meta-marketing-api meta-business-manager facebook instagram tiktok-ads
        tiktok-creative-center appier moloco apple-search-ads google-ads google-ads-api google-trends naver naver-blog
        naver-smartplace naver-place naver-search-ads naver-searchad naver-search-api naver-datalab youtube pinterest linkedin-ads
        kakao-moment app-store play-store""",
    "CRM·메시지": "braze kakao-alimtalk brevo mailchimp klaviyo sendgrid customer-io onesignal",
    "분석·계측": """amplitude mixpanel ga4 gtm gtag skadnetwork skan appsflyer adjust looker-studio tableau metabase
        google-search-console hotjar""",
    "데이터 파이프라인": """bigquery snowflake redshift databricks gcp google-cloud gcloud aws-s3 aws-lambda athena airflow dbt spark kafka
        apps-script google-apps-script clasp google-sheets sheets-api sqlite better-sqlite3 duckdb mysql cloud-run cloud-scheduler""",
    "웹·배포": """git gh gh-cli github github-cli github-actions gitlab git-lfs git-for-windows git-bash ripgrep vercel netlify resend nextjs
        next.js cloudflare cloudflare-r2 aws docker kubernetes terraform nginx react vue svelte turbopack webpack next-intl tailwind shadcn
        radix-ui json-ld schema-org schema.org node nodejs bun deno pnpm npm yarn uv vite cors zod react-pdf prosemirror tiptap tanstack-query
        apollo trpc express nestjs django fastapi flask electron supabase postgres postgrest mongodb redis prisma typescript python pyyaml
        numpy pandas perl zsh bash powershell windows launchd macos homebrew linux ubuntu 1password secret-manager gcp-secret-manager
        naver-maps google-maps openstreetmap kakao kakaopay stripe toss-payments""",
    "모바일": """avfoundation photokit swiftui swift firebase ios ios-safari ios-simulator android kotlin flutter appium maestro
        react-native expo xcode onnx kakaotalk""",
    "Claude·에이전트": """claude-code claude claude-ai anthropic codex codex-cli opencode openai gemini-cli cursor copilot chatgpt perplexity
        langchain llamaindex rag mcp superpowers skill-creator llm-wiki-pattern""",
    "브라우저·자동화": """playwright chrome chromium google-chrome chrome-extension chrome-extensions chrome-debugger manifest-v3 mv3
        applescript osascript jxa curl_cffi curl-cffi webfetch yt-dlp jsdom selenium puppeteer n8n zapier""",
    "디자인·이미지": """figma pretendard gpt-image nano-banana-pro midjourney stable-diffusion rembg pillow sharp sips cairosvg ffmpeg
        higgsfield heygen gsap framer-motion hyperframes webgl threejs apple-vision tesseract opus web-audio photoshop illustrator canva""",
    "검증·품질": "pytest vitest jest eslint cypress sonarqube",
    # 엔티티로는 못 가린다. 법규·업계 기준처럼 제품과 무관한 사실이라 직접 분류(--manual)로만 채운다
    "사업·업종 지식": "",
    "협업·문서": """slack notion dooray google-chat confluence jira atlassian atlassian-mcp gmail google-drive google-docs linear telegram
        obsidian apple-numbers numbers apple-pages openpyxl excel docx poppler microsoft-teams""",
}
OF = {e: a for a, s in AREAS.items() for e in s.split()}
# 분야를 말해 주지 않는 이름 — 저장소 이름이라 어떤 일이든 들어 있다
NEUTRAL = {"lab"}
# 엔티티가 없을 때만 쓰는 종류→분야
BY_KIND = {"verification": "검증·품질", "craft-visual": "디자인·이미지"}


def split_note(text):
    """(frontmatter 줄 목록, 본문) 으로 나눈다. frontmatter 가 없으면 (None, text)."""
    if not text.startswith("---\n"):
        return None, text
    end = text.find("\n---\n", 4)
    if end < 0:
        return None, text
    return text[4:end].split("\n"), text[end + 5:]


def field(lines, key):
    """frontmatter 한 줄 값. 없으면 None."""
    for line in lines:
        if line.startswith(key + ":"):
            return line.split(":", 1)[1].strip()
    return None


def clean_title(body, stem):
    """본문 H1 을 별칭으로 쓸 글로 바꾼다. 굵게·위키링크 표시만 걷어낸다."""
    m = re.search(r"^#\s+(.+)$", body, re.M)
    t = m.group(1).strip() if m else stem
    t = re.sub(r"\[\[(?:[^\]|]+\|)?([^\]]+)\]\]", r"\1", t).replace("**", "")
    return unicodedata.normalize("NFC", re.sub(r"\s+", " ", t)).strip()


def cited_by():
    """노트 → 그 노트를 인용한 페이지 이름 목록."""
    out = collections.defaultdict(list)
    for d in ("entities", "concepts"):
        for p in sorted(glob.glob(os.path.join(WIKI, "wiki", d, "*.md"))):
            with open(p, encoding="utf-8") as f:
                for x in set(re.findall(r"\[\[([^\]|#]+)", f.read())):
                    out[x].append(os.path.basename(p)[:-3])
    return out


def vote(names):
    """이름들의 분야 중 가장 많은 것. 같으면 먼저 나온 것 — 노트는 주된 제품을 앞에 적는다."""
    hits = [OF[n] for n in names if n in OF]
    return max(hits, key=lambda a: (hits.count(a), -hits.index(a))) if hits else None


def decide(lines, stem, cites, manual):
    """(분야, 근거). 못 정하면 (None, '남음')."""
    if stem in manual:
        return manual[stem], "직접 분류"
    ents = [e.strip() for e in (field(lines, "entities") or "").strip("[]").split(",") if e.strip()]
    area = vote([e for e in ents if e not in NEUTRAL])
    if area:
        return area, "엔티티"
    kind = field(lines, "kind")
    # type 을 단 새 노트의 kind 는 옛 코드를 위해 type 에서 채운 값이다(principle 도 verification). 분야의 근거가 못 된다
    if kind in BY_KIND and field(lines, "type") is None:
        return BY_KIND[kind], "종류"
    area = vote(cites.get(stem, []))
    return (area, "인용한 페이지") if area else (None, "남음")


def note_props(text, stem, cites=None):
    """노트 원문 → frontmatter 맨 위에 더할 줄 목록(aliases·area). 이미 있는 칸은 건드리지 않는다."""
    lines, body = split_note(text)
    if lines is None:
        return []
    add = []
    if field(lines, "aliases") is None:
        # JSON 문자열은 YAML 큰따옴표 문자열로도 읽힌다 — 콜론·백틱·대괄호가 든 제목을 안전하게 담는다
        add.append(f"aliases: [{json.dumps(clean_title(body, stem), ensure_ascii=False)}]")
    if field(lines, "area") is None:
        area = decide(lines, stem, cites or {}, {})[0]
        if area:
            add.append(f"area: {area}")
    return add


def read_manual(path):
    """탭으로 나눈 '노트 이름<TAB>분야'. 모르는 분야가 있으면 멈춘다."""
    out = {}
    with open(path, encoding="utf-8") as f:
        for i, line in enumerate(f, 1):
            if not line.strip():
                continue
            stem, area = line.rstrip("\n").split("\t")[:2]
            if area not in AREAS:
                sys.exit(f"{path}:{i} 모르는 분야입니다: {area}")
            out[stem] = area
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--manual")
    ap.add_argument("--left")
    ap.add_argument("--dump", help="노트별 판정을 적을 파일(확인용)")
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args()
    manual = read_manual(a.manual) if a.manual else {}
    cites, how, areas, left, dump, changed = cited_by(), collections.Counter(), collections.Counter(), [], [], 0
    for p in sorted(glob.glob(os.path.join(INBOX, "*.md"))):
        stem = os.path.basename(p)[:-3]
        with open(p, encoding="utf-8", newline="") as f:
            text = f.read()
        lines, body = split_note(text)
        if lines is None or field(lines, "dedup_key") is None:
            how["건너뜀(노트 아님)"] += 1
            continue
        title, add = clean_title(body, stem), []
        if field(lines, "aliases") is None:
            # JSON 문자열은 YAML 큰따옴표 문자열로도 읽힌다 — 콜론·백틱·대괄호가 든 제목을 안전하게 담는다
            add.append(f"aliases: [{json.dumps(title, ensure_ascii=False)}]")
        area = field(lines, "area")
        if area is None:
            area, why = decide(lines, stem, cites, manual)
            how[why] += 1
            if area:
                add.append(f"area: {area}")
            else:
                left.append((stem, field(lines, "kind"), field(lines, "project"), field(lines, "entities"), title))
        else:
            how["이미 있음"] += 1
        areas[area or "(비어 있음)"] += 1
        dump.append((stem, area or "", title))
        if add:
            changed += 1
            if a.apply:
                tmp = p + ".tmp"
                with open(tmp, "w", encoding="utf-8", newline="") as f:
                    f.write("---\n" + "\n".join(add + lines) + "\n---\n" + body)
                oscompat.replace(tmp, p)
    for path, rows in ((a.left, left), (a.dump, dump)):
        if path:
            with open(path, "w", encoding="utf-8", newline="\n") as f:
                f.writelines("\t".join(str(x) for x in r) + "\n" for r in rows)
    print("근거", dict(how))
    print("분야", areas.most_common())
    print(("고친 노트" if a.apply else "고칠 노트(미리 보기)"), changed)


if __name__ == "__main__":
    main()
