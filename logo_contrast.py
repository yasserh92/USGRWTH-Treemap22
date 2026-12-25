# -*- coding: utf-8 -*-
"""Build adaptive Treemap logo SVGs without adding decorative outlines."""
from pathlib import Path
import colorsys, re, xml.etree.ElementTree as ET

TILE_COLORS={
 'AAPL':'#6b7385','MSFT':'#0a6cf0','NVDA':'#6cc22a','AMZN':'#fb8c1a','GOOGL':'#25364B','GOOG':'#2B3D52',
 'AVGO':'#8a2aa8','META':'#1473f0','LLY':'#f0286e','TSLA':'#c0212a','AMD':'#0f8a7a','V':'#0b4fb8','MU':'#0aa0aa',
 'XOM':'#b0182a','JNJ':'#0f2f66','ABBV':'#5b2a8a','MA':'#1566c8','CVX':'#0b5fc4','PG':'#0f6fd8','KO':'#e02a35',
 'CSCO':'#1fa0dc','HD':'#fb6a0a','PLTR':'#0b2a50','MRK':'#0f4f9a','UNH':'#0f3f8f','RTX':'#1c1c1c',
 'INTC':'#0f5fd0','AMAT':'#0a8f9f','LRCX':'#5b2a9a','ORCL':'#d4202e','CASH':'#6b7385'
}
DRAW={'path','rect','circle','ellipse','polygon','polyline','line','text','use'}

def _color(value):
    if not value: return None
    s=value.strip().lower()
    if s in ('none','transparent','currentcolor','inherit') or s.startswith('url('): return None
    if s.startswith('#'):
        t=s[1:]
        if len(t)==3: t=''.join(c*2 for c in t)
        if len(t)==8: t=t[:6]
        if len(t)==6:
            try:return tuple(int(t[i:i+2],16) for i in (0,2,4))
            except ValueError:return None
    m=re.fullmatch(r'rgba?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)(?:\s*,\s*[\d.]+)?\s*\)',s)
    return tuple(map(int,m.groups())) if m else {'black':(0,0,0),'white':(255,255,255)}.get(s)

def _style(el):
    d={}
    for part in el.attrib.get('style','').split(';'):
        if ':' in part:
            k,v=part.split(':',1);d[k.strip().lower()]=v.strip()
    return d

def _hsv(rgb): return tuple(x*(360 if i==0 else 1) for i,x in enumerate(colorsys.rgb_to_hsv(*(v/255 for v in rgb))))
def _lum(rgb):
    a=[]
    for v in rgb:
        x=v/255;a.append(x/12.92 if x<=.04045 else ((x+.055)/1.055)**2.4)
    return .2126*a[0]+.7152*a[1]+.0722*a[2]
def _contrast(a,b):
    x,y=sorted((_lum(a),_lum(b)),reverse=True);return (x+.05)/(y+.05)
def _hd(a,b):return abs((a-b+180)%360-180)

def _visible_paints(root):
    gradients={}
    for el in root.iter():
        if el.tag.split('}')[-1] in ('linearGradient','radialGradient') and el.attrib.get('id'):
            vals=[]
            for stop in el:
                st=_style(stop);c=stop.attrib.get('stop-color',st.get('stop-color'))
                rgb=_color(c)
                if rgb: vals.append(rgb)
            gradients[el.attrib['id']]=vals
    out=[]
    for el in root.iter():
        if el.tag.split('}')[-1] not in DRAW: continue
        st=_style(el)
        fill=el.attrib.get('fill',st.get('fill'))
        if fill is None: fill=root.attrib.get('fill','#000000')
        if fill.startswith('url('):
            m=re.search(r'#([\w.-]+)',fill)
            if m: out.extend(gradients.get(m.group(1),[]))
        else:
            c=_color(fill)
            if c: out.append(c)
        stroke=el.attrib.get('stroke',st.get('stroke'))
        c=_color(stroke)
        if c: out.append(c)
    return out

def _needs_white(colors,bghex):
    bg=_color(bghex) or (64,80,96)
    hues=[]
    for c in colors:
        h,s,v=_hsv(c)
        if s>=.22 and v>=.12 and not any(_hd(h,x)<=28 for x in hues): hues.append(h)
    # Real multi-colour marks stay coloured, even when one component resembles the tile.
    if len(hues)>=2:return False
    chrom=[c for c in colors if _hsv(c)[1]>=.22 and _hsv(c)[2]>=.12]
    if not chrom:
        return min((_contrast(c,bg) for c in colors),default=1)<4.5
    rgb=tuple(sorted(c[i] for c in chrom)[len(chrom)//2] for i in range(3))
    lh,ls,lv=_hsv(rgb);bh,bs,bv=_hsv(bg)
    delta=_hd(lh,bh) if bs>=.18 else 180
    return delta<=34 and (abs(lv-bv)<=.50 or _contrast(rgb,bg)<4.6)

def _white_svg(root):
    # Keep explicit fill='none' for line-only marks (such as Oracle's ring).
    root_fill=root.attrib.get('fill')
    if root_fill is None or root_fill.strip().lower()!='none': root.attrib['fill']='#FFFFFF'
    for el in root.iter():
        if el.tag.split('}')[-1] not in DRAW: continue
        st=_style(el)
        fill=el.attrib.get('fill',st.get('fill'))
        if fill!='none':
            if 'fill' in el.attrib: el.attrib['fill']='#FFFFFF'
            elif 'fill' in st:
                st['fill']='#FFFFFF';el.attrib['style']=';'.join(f'{k}:{v}' for k,v in st.items())
        stroke=el.attrib.get('stroke',st.get('stroke'))
        if stroke and stroke!='none':
            if 'stroke' in el.attrib: el.attrib['stroke']='#FFFFFF'
            elif 'stroke' in st:
                st['stroke']='#FFFFFF';el.attrib['style']=';'.join(f'{k}:{v}' for k,v in st.items())
    for el in root.iter():
        if el.tag.split('}')[-1]=='stop':
            if 'stop-color' in el.attrib:el.attrib['stop-color']='#FFFFFF'
            st=_style(el)
            if 'stop-color' in st:
                st['stop-color']='#FFFFFF';el.attrib['style']=';'.join(f'{k}:{v}' for k,v in st.items())
    return root

def rebuild_adaptive_logos(root_dir, holdings):
    root_dir=Path(root_dir)
    tile_dir=root_dir/'logos_adaptive'; tile_dir.mkdir(exist_ok=True)
    dark_modal_dir=root_dir/'logos_modal_dark'; dark_modal_dir.mkdir(exist_ok=True)
    ET.register_namespace('', 'http://www.w3.org/2000/svg')
    made=0
    for h in holdings:
        ticker=str(h.get('ticker') or '').upper()
        if not ticker or ticker=='CASH':continue
        src=root_dir/'logos_color'/f'{ticker}.svg'
        if not src.is_file():
            rel=h.get('logo') or f'logos/{ticker}.svg';src=root_dir/rel
        if not src.is_file():continue
        try:
            # Treemap: white only when a single-colour mark blends with its own tile.
            tree=ET.parse(src);svg=tree.getroot()
            tile_svg=svg
            if _needs_white(_visible_paints(svg),TILE_COLORS.get(ticker,h.get('brand_color','#40556b'))):
                tile_svg=_white_svg(ET.fromstring(ET.tostring(svg,encoding='unicode')))
            ET.ElementTree(tile_svg).write(tile_dir/f'{ticker}.svg',encoding='utf-8',xml_declaration=False)
            # Dark modal: preserve coloured/multicolour marks; turn only low-contrast monochrome marks white.
            dark_svg=ET.fromstring(ET.tostring(svg,encoding='unicode'))
            if _needs_white(_visible_paints(dark_svg),'#17232F'):
                dark_svg=_white_svg(dark_svg)
            ET.ElementTree(dark_svg).write(dark_modal_dir/f'{ticker}.svg',encoding='utf-8',xml_declaration=False)
            made+=1
        except Exception:
            continue
    return made
