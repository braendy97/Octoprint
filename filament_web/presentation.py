import flask
import html
import qrcode

CSS = '\n* { box-sizing: border-box; }\n\nbody {\n    font-family: Arial, sans-serif;\n    background: #f1f3f5;\n    color: #20252b;\n    margin: 0;\n    padding: 18px;\n}\n\n.panel {\n    max-width: 560px;\n    margin: 12px auto;\n    background: white;\n    padding: 22px;\n    border-radius: 14px;\n    border: 1px solid #ddd;\n}\n\nh1 { margin-top: 0; font-size: 25px; }\nh2 { font-size: 20px; }\n\na {\n    color: #185ba5;\n    display: inline-block;\n    margin: 8px 0;\n}\n\ninput {\n    padding: 10px;\n    font-size: 18px;\n    width: 120px;\n}\n\nbutton {\n    padding: 12px 18px;\n    font-size: 16px;\n    cursor: pointer;\n}\n\n\n#register input,\n#mv-camera,\n#mv-gallery {\n    width: 100%;\n    max-width: 100%;\n}\n\n.notice {\n    background: #fff3d4;\n    border-radius: 8px;\n    padding: 12px;\n}\n\n.sheet {\n    display: grid;\n    grid-template-columns: repeat(5, 35mm);\n    grid-template-rows: repeat(6, 40mm);\n    gap: 2mm;\n    width: 183mm;\n    margin: 12px auto;\n    background: white;\n}\n\n.label {\n    width: 35mm;\n    height: 40mm;\n    border: 0.2mm dashed #aaa;\n    display: flex;\n    flex-direction: column;\n    align-items: center;\n    justify-content: center;\n    overflow: hidden;\n    background: white;\n    color: black;\n    break-inside: avoid;\n}\n\n.qr {\n    width: 29mm;\n    height: 29mm;\n    display: block;\n}\n\n.rollid {\n    font-size: 14pt;\n    font-weight: bold;\n    line-height: 6mm;\n}\n\n.brand {\n    font-size: 7pt;\n    line-height: 3mm;\n}\n\n.sheet-scroll { overflow-x: auto; }\n\n@page {\n    size: A4 portrait;\n    margin: 10mm;\n}\n\n@media print {\n    body {\n        background: white;\n        padding: 0;\n        margin: 0;\n    }\n\n    .no-print { display: none !important; }\n    .sheet-scroll { overflow: visible; }\n\n    .sheet {\n        margin: 0 auto;\n        padding: 0;\n    }\n}\n'

def page(title, content):
    result = "<!DOCTYPE html><html lang='de'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width, initial-scale=1'><title>" + html.escape(title) + '</title><style>' + CSS + '</style></head><body>' + content + '</body></html>'
    response = flask.Response(result, mimetype='text/html')
    response.headers['Cache-Control'] = 'no-store'
    response.headers['X-Content-Type-Options'] = 'nosniff'
    response.headers['Referrer-Policy'] = 'no-referrer'
    return response

def qr_svg(value):
    qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, box_size=1, border=4)
    qr.add_data(value)
    qr.make(fit=True)
    matrix = qr.get_matrix()
    size = len(matrix)
    path = ''.join((f'M{x} {y}h1v1h-1z' for y, row in enumerate(matrix) for x, black in enumerate(row) if black))
    return f'<svg class="qr" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {size} {size}" shape-rendering="crispEdges"><rect width="{size}" height="{size}" fill="white"/><path d="{path}" fill="black"/></svg>'
