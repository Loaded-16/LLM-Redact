"""Builds Word files full of (made-up) personal details in every hiding spot."""
import io
import sys
import zipfile

W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
R = 'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
OFFICE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
XML = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'

# Every made-up value in the contract, in the spelling(s) it is written with.
SECRETS = [
    "Rami", "Haddad", "Nadine", "Saab", "Karim", "Aoun", "Elie", "Mansour", "Georges", "Khoury", "Lina", "Azar",
    "Maya", "Fares", "Tarek", "Fahd", "Qahtani", "rami.haddad@acme.com", "nadine@brandco.com", "123 456", "234 567",
    "+966 50 123 4567", "966501234567", "LB62", "0999", "9114", "0012345678901", "RL1234567", "جاد", "كريم", "٠٣ ١٢٣ ٤٥٦",
    "jhaddad", "Secret Template", "Payroll", "Cedar Holding", "GPS",
]
KEPT = ["70 000 000 LBP", "USD 12,500", "ceramic studio", "الميزانية"]


def r(text, props=""):
    return f'<w:r>{"<w:rPr>" + props + "</w:rPr>" if props else ""}<w:t xml:space="preserve">{text}</w:t></w:r>'


def p(*runs, ppr=""):
    return f'<w:p>{"<w:pPr>" + ppr + "</w:pPr>" if ppr else ""}{"".join(runs)}</w:p>'


def field(instr, result):
    return ('<w:r><w:fldChar w:fldCharType="begin"/></w:r>'
            + "".join(f'<w:r><w:instrText xml:space="preserve">{i}</w:instrText></w:r>' for i in instr)
            + '<w:r><w:fldChar w:fldCharType="separate"/></w:r>' + r(result) + '<w:r><w:fldChar w:fldCharType="end"/></w:r>')


def jpeg():
    from PIL import Image
    im = Image.new("RGB", (60, 40), (200, 120, 40))
    ex = im.getexif()
    ex[0x013B] = "Rami Haddad"
    ex[0x010E] = "GPS Payroll"
    buf = io.BytesIO()
    im.save(buf, "JPEG", exif=ex, comment=b"Rami Haddad")
    return buf.getvalue()


def xlsx():
    from openpyxl import Workbook
    wb = Workbook()
    wb.active.append(["Payroll", "Rami Haddad"])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def body():
    drawing = (
        '<w:r><w:drawing><wp:inline xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing">'
        '<wp:extent cx="900000" cy="600000"/><wp:docPr id="7" name="rami_haddad_passport.jpg" descr="Portrait of Rami Haddad"/>'
        '<a:graphic xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture">'
        '<pic:pic xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture"><pic:nvPicPr><pic:cNvPr id="0" name="rami_haddad_passport.jpg"/><pic:cNvPicPr/></pic:nvPicPr>'
        '<pic:blipFill><a:blip r:embed="rIdImg"/><a:stretch><a:fillRect/></a:stretch></pic:blipFill>'
        '<pic:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="900000" cy="600000"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom></pic:spPr>'
        '</pic:pic></a:graphicData></a:graphic></wp:inline></w:drawing></w:r>')
    chart = (
        '<w:r><w:drawing><wp:inline xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing">'
        '<wp:extent cx="4000000" cy="2000000"/><wp:docPr id="8" name="Chart 1"/>'
        '<a:graphic xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/chart">'
        '<c:chart xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart" r:id="rIdChart"/></a:graphicData></a:graphic></wp:inline></w:drawing></w:r>')
    box = p(r("Text box: call Lina Azar on +961 71 234 567"))
    textbox = (
        '<w:r><mc:AlternateContent><mc:Choice Requires="wps"><w:drawing>'
        '<wp:inline xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"><wp:extent cx="3000000" cy="600000"/><wp:docPr id="9" name="Text Box 1"/>'
        '<a:graphic xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"><a:graphicData uri="http://schemas.microsoft.com/office/word/2010/wordprocessingShape">'
        '<wps:wsp><wps:cNvSpPr txBox="1"/><wps:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="3000000" cy="600000"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom></wps:spPr>'
        f'<wps:txbx><w:txbxContent>{box}</w:txbxContent></wps:txbx><wps:bodyPr/></wps:wsp></a:graphicData></a:graphic></wp:inline></w:drawing></mc:Choice>'
        '<mc:Fallback><w:pict><v:shape id="s1" type="#_x0000_t202" style="width:236pt;height:47pt" alt="Box for Lina Azar">'
        f'<v:textbox><w:txbxContent>{box}</w:txbxContent></v:textbox></v:shape></w:pict></mc:Fallback></mc:AlternateContent></w:r>')
    cell = lambda t: f'<w:tc><w:tcPr><w:tcW w:w="3000" w:type="dxa"/></w:tcPr>{p(r(t))}</w:tc>'
    row = lambda *c: "<w:tr>" + "".join(cell(t) for t in c) + "</w:tr>"
    who = lambda n: f'w:id="{n}" w:author="Rami Haddad" w:date="2026-12-01T10:00:00Z"'
    return "".join([
        p(r("Services Agreement"), ppr='<w:pStyle w:val="Heading1"/>'),
        # One name cut into three pieces with different formatting, and a phone with a special hyphen.
        p(r("This agreement is made with "), r("Ra", "<w:b/>"), '<w:proofErr w:type="spellStart"/>', r("mi Had", "<w:b/><w:i/>"), r("dad", "<w:i/>"),
          r(" (rami.haddad@"), r("acme.com"), r(", 03 123"), '<w:r><w:noBreakHyphen/></w:r>', r("456) for a fee of USD 12,500.")),
        p(r("The budget is 70 000 000 LBP for the ceramic studio. Rami may start in May, if the client may agree.")),
        p(r("Pay to IBAN LB62 0999 0000 0001 "), r("0019 0122 9114", "<w:b/>"), r(" or account no 0012345678901. Passport No: RL1234567.")),
        p(r("Our Riyadh contact is Fahd Al Qahtani, +966 50 123 4567, whatsapp 966501234567.")),
        p(r("اتصل بجاد أو كريم على الرقم ٠٣ ١٢٣ ٤٥٦ بخصوص الميزانية"), ppr="<w:bidi/>"),
        p(r("First clause for the producer"), ppr='<w:pStyle w:val="ListNumber"/>'),
        # Tracked changes: a replaced name, a deleted paragraph's text, and an insertion someone else deleted.
        p(r("Signed by "), f'<w:del {who(21)}><w:r><w:delText>Elie</w:delText></w:r></w:del>', f'<w:ins {who(22)}>{r("Georges")}</w:ins>', r(" Khoury on behalf of the client"),
          f'<w:ins {who(23)}>{r(" with ")}<w:del w:id="24" w:author="Tarek Fares" w:date="2026-12-01T10:00:00Z"><w:r><w:delText>Maya Fares present</w:delText></w:r></w:del></w:ins>', r(".")),
        p(f'<w:del {who(25)}><w:r><w:delText xml:space="preserve">Formerly handled by Elie Mansour, 03 123 456.</w:delText></w:r></w:del>'),
        "<w:tbl><w:tblPr><w:tblStyle w:val=\"TableGrid\"/><w:tblW w:w=\"9000\" w:type=\"dxa\"/><w:tblCaption w:val=\"Contacts of Rami Haddad\"/></w:tblPr><w:tblGrid><w:gridCol w:w=\"3000\"/><w:gridCol w:w=\"3000\"/><w:gridCol w:w=\"3000\"/></w:tblGrid>",
        row("Name", "Account No", "Fee"), row("Karim Aoun", "0012345678901", "9000000"), row("Nadine Saab", "77123456", "8500000"), "</w:tbl>",
        p('<w:hyperlink r:id="rIdLink" w:tooltip="Write to Nadine Saab">', r("write to us"), "</w:hyperlink>", r(" or "),
          field([' HYPERLINK "mailto:nadine@', 'brandco.com" '], "by email"), r(" file "), field([" FILENAME \\p "], "/Users/jhaddad/Rami Haddad contract.docx")),
        p('<w:bookmarkStart w:id="3" w:name="Rami_Haddad_clause"/>', r("Clause"), '<w:bookmarkEnd w:id="3"/>', r(" see "), field([" REF Rami_Haddad_clause \\h "], "Clause"),
          r("Hidden note about Karim Aoun", "<w:vanish/>")),
        p(r("Picture "), drawing), p(chart), p(textbox),
        p(r("Attached: "), '<w:object><v:shape id="ole1" style="width:60pt;height:40pt"><v:imagedata r:id="rIdImg" o:title="Rami Haddad payroll"/></v:shape>'
          '<o:OLEObject Type="Embed" ProgID="Excel.Sheet.12" ShapeID="ole1" DrawAspect="Icon" ObjectID="_1" r:id="rIdOle"/></w:object>'.join(["<w:r>", "</w:r>"])),
        '<w:sdt><w:sdtPr><w:alias w:val="Client Rami Haddad"/><w:tag w:val="client"/><w:dataBinding w:xpath="/a/b" w:storeItemID="{11111111-2222-3333-4444-555555555555}"/></w:sdtPr><w:sdtContent>', p(r("Client: Rami Haddad")), "</w:sdtContent></w:sdt>",
        p('<w:commentRangeStart w:id="0"/>', r("Payment terms"), '<w:commentRangeEnd w:id="0"/><w:r><w:commentReference w:id="0"/></w:r>', r(" apply"),
          '<w:r><w:footnoteReference w:id="2"/></w:r><w:r><w:endnoteReference w:id="2"/></w:r>'),
        p(r("End of the agreement"), ppr='<w:pStyle w:val="HaddadBody"/>'),
    ])


def contract():
    import docx
    d = docx.Document()
    d.core_properties.author = "Rami Haddad"
    d.core_properties.title = "Cedar Holding contract"
    d.sections[0].header.paragraphs[0].text = "Confidential: Nadine Saab"
    d.sections[0].footer.paragraphs[0].text = "Prepared by Tarek Fares"
    buf = io.BytesIO()
    d.save(buf)
    z = zipfile.ZipFile(buf)
    parts = {n: z.read(n) for n in z.namelist()}

    doc = parts["word/document.xml"].decode()
    head, tail = doc.split("<w:body>")
    sect = tail[tail.index("<w:sectPr"):]
    head = (f'{XML}<w:document {W} {R} xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006" xmlns:v="urn:schemas-microsoft-com:vml" '
            'xmlns:o="urn:schemas-microsoft-com:office:office" xmlns:wps="http://schemas.microsoft.com/office/word/2010/wordprocessingShape">')
    parts["word/document.xml"] = (head + "<w:body>" + body() + sect).encode()

    def note(kind, text):
        return (f'{XML}<w:{kind}s {W}><w:{kind} w:type="separator" w:id="0"><w:p><w:r><w:separator/></w:r></w:p></w:{kind}>'
                f'<w:{kind} w:id="2">{p(r(text))}</w:{kind}></w:{kind}s>').encode()

    parts["word/footnotes.xml"] = note("footnote", "Footnote: Maya Fares approved it.")
    parts["word/endnotes.xml"] = note("endnote", "Endnote: ask Karim Aoun.")
    parts["word/comments.xml"] = (f'{XML}<w:comments {W}><w:comment w:id="0" w:author="Nadine Saab" w:initials="NS" w:date="2026-12-02T09:00:00Z">'
                                  f'{p(r("Check this with Rami Haddad on 03 123 456"))}</w:comment></w:comments>').encode()
    parts["word/people.xml"] = (f'{XML}<w15:people xmlns:w15="http://schemas.microsoft.com/office/word/2012/wordml"><w15:person w15:author="Nadine Saab">'
                                '<w15:presenceInfo w15:providerId="AD" w15:userId="S::nadine@brandco.com::1"/></w15:person></w15:people>').encode()
    parts["customXml/item1.xml"] = b"<client><name>Rami Haddad</name></client>"
    parts["docProps/custom.xml"] = (f'{XML}<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/custom-properties" xmlns:vt="http://schemas.openxmlformats.org/officeDocument/2006/docPropsVTypes">'
                                    '<property fmtid="{D5CDD505-2E9C-101B-9397-08002B2CF9AE}" pid="2" name="Client"><vt:lpwstr>Cedar Holding</vt:lpwstr></property></Properties>').encode()
    parts["word/media/image9.jpg"] = jpeg()
    parts["word/embeddings/Payroll_Rami.xlsx"] = xlsx()
    parts["word/charts/chart1.xml"] = (
        f'{XML}<c:chartSpace xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" {R}><c:chart>'
        '<c:title><c:tx><c:rich><a:bodyPr/><a:p><a:r><a:t>Fees of Ra</a:t></a:r><a:r><a:t>mi Haddad</a:t></a:r></a:p></c:rich></c:tx></c:title><c:plotArea><c:layout/><c:barChart><c:barDir val="col"/><c:ser><c:idx val="0"/><c:order val="0"/>'
        "<c:cat><c:strRef><c:f>'Payroll Rami'!$A$1:$A$2</c:f><c:strCache><c:ptCount val=\"2\"/><c:pt idx=\"0\"><c:v>Karim Aoun</c:v></c:pt><c:pt idx=\"1\"><c:v>Studio</c:v></c:pt></c:strCache></c:strRef></c:cat>"
        "<c:val><c:numRef><c:f>'Payroll Rami'!$B$1:$B$2</c:f><c:numCache><c:ptCount val=\"2\"/><c:pt idx=\"0\"><c:v>1200</c:v></c:pt><c:pt idx=\"1\"><c:v>900</c:v></c:pt></c:numCache></c:numRef></c:val></c:ser>"
        '<c:axId val="1"/><c:axId val="2"/></c:barChart><c:catAx><c:axId val="1"/><c:scaling/><c:delete val="0"/><c:axPos val="b"/><c:crossAx val="2"/></c:catAx><c:valAx><c:axId val="2"/><c:scaling/><c:delete val="0"/><c:axPos val="l"/><c:crossAx val="1"/></c:valAx></c:plotArea></c:chart>'
        '<c:externalData r:id="rId1"><c:autoUpdate val="0"/></c:externalData></c:chartSpace>').encode()
    rel = lambda i, t, target, ext="": f'<Relationship Id="{i}" Type="{t}" Target="{target}"{ext}/>'
    head = f'{XML}<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    parts["word/charts/_rels/chart1.xml.rels"] = (head + rel("rId1", OFFICE + "/package", "../embeddings/Payroll_Rami.xlsx") + "</Relationships>").encode()
    parts["word/_rels/settings.xml.rels"] = (head + rel("rId1", OFFICE + "/attachedTemplate", "file:///Users/jhaddad/Secret%20Template.dotx", ' TargetMode="External"') + "</Relationships>").encode()
    settings = parts["word/settings.xml"].decode()
    # Word is strict about the order inside settings: the template goes after the view options.
    settings = settings.replace("<w:zoom ", '<w:zoom w:percent="100" ', 1) if "w:percent" not in settings else settings
    after = ("linkStyles", "stylePaneFormatFilter", "trackRevisions", "documentProtection", "defaultTabStop")
    at = min(settings.index(f"<w:{n}") for n in after if f"<w:{n}" in settings)
    parts["word/settings.xml"] = (settings[:at] + '<w:attachedTemplate xmlns:r="' + OFFICE + '" r:id="rId1"/>' + settings[at:]).encode()
    styles = parts["word/styles.xml"].decode()
    parts["word/styles.xml"] = styles.replace("</w:styles>", '<w:style w:type="paragraph" w:customStyle="1" w:styleId="HaddadBody"><w:name w:val="Haddad Body"/><w:basedOn w:val="Normal"/><w:rPr><w:color w:val="AA0000"/></w:rPr></w:style></w:styles>').encode()
    parts["word/_rels/document.xml.rels"] = parts["word/_rels/document.xml.rels"].replace(b"</Relationships>", (
        rel("rIdFn", OFFICE + "/footnotes", "footnotes.xml") + rel("rIdEn", OFFICE + "/endnotes", "endnotes.xml") + rel("rIdCm", OFFICE + "/comments", "comments.xml")
        + rel("rIdPp", "http://schemas.microsoft.com/office/2011/relationships/people", "people.xml")
        + rel("rIdImg", OFFICE + "/image", "media/image9.jpg") + rel("rIdChart", OFFICE + "/chart", "charts/chart1.xml") + rel("rIdOle", OFFICE + "/package", "embeddings/Payroll_Rami.xlsx")
        + rel("rIdLink", OFFICE + "/hyperlink", "mailto:nadine@brandco.com?subject=Rami%20Haddad", ' TargetMode="External"') + "</Relationships>").encode())
    parts["_rels/.rels"] = parts["_rels/.rels"].replace(b"</Relationships>", (rel("rIdCp", OFFICE + "/custom-properties", "docProps/custom.xml") + "</Relationships>").encode())
    ct = "application/vnd.openxmlformats-officedocument."
    over = lambda n, t: f'<Override PartName="/{n}" ContentType="{t}"/>'
    parts["[Content_Types].xml"] = parts["[Content_Types].xml"].replace(b"</Types>", (
        '<Default Extension="jpg" ContentType="image/jpeg"/><Default Extension="xlsx" ContentType="' + ct + 'spreadsheetml.sheet"/>'
        + over("word/footnotes.xml", ct + "wordprocessingml.footnotes+xml") + over("word/endnotes.xml", ct + "wordprocessingml.endnotes+xml")
        + over("word/comments.xml", ct + "wordprocessingml.comments+xml") + over("word/people.xml", ct + "wordprocessingml.people+xml")
        + over("word/charts/chart1.xml", ct + "drawingml.chart+xml") + over("docProps/custom.xml", ct + "custom-properties+xml") + "</Types>").encode())
    return pack(parts)


def pack(parts):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for n, data in parts.items():
            z.writestr(n, data)
    return buf.getvalue()


if __name__ == "__main__":
    with open(sys.argv[1], "wb") as f:
        f.write(contract())
