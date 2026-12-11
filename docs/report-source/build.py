"""Build report.pdf from report.html + style.css (weasyprint), then place Fig. 1 (figures/fig1-layers.pdf).
Needs: pip install weasyprint pymupdf. Run: python build.py"""
import os, re, pymupdf, weasyprint
here = os.path.dirname(os.path.abspath(__file__))
css = open(os.path.join(here, 'style.css')).read()
css = re.sub(r'@page \{.*?\n\}\n@page :first \{[^}]*\}', '', css, flags=re.S)
html = open(os.path.join(here, 'report.html')).read().replace('/*CSS*/', css)
tmp = os.path.join(here, '_body.pdf')
weasyprint.HTML(string=html, base_url=here + '/').write_pdf(tmp)
doc = pymupdf.open(tmp)
fig = pymupdf.open(os.path.join(here, 'figures', 'fig1-layers.pdf'))
top = doc[0].search_for('FIGMARK1')[0].y0 - 0.6
w, h = fig[0].rect.width, fig[0].rect.height
doc[0].show_pdf_page(pymupdf.Rect(37.5, top, 37.5 + w, top + h), fig, 0)
doc.set_metadata({'title': 'Triplet D: A Simulated City, Its Brain and Its Guardian',
                  'subject': 'TSYP14 City Brain Convergence, Phase 2 report'})
out = os.path.join(here, 'report.pdf')
doc.save(out, garbage=3, deflate=True); doc.close(); os.remove(tmp)
print('wrote', out, '-', len(pymupdf.open(out)), 'pages')
