"""Make a printable QR code PNG pointing at the sign-in page.

Usage: python make_qr.py https://range.example.org/ [output.png]
Needs: pip install "qrcode[pil]"
"""
import sys

try:
    import qrcode
except ImportError:
    sys.exit('qrcode not installed: pip install "qrcode[pil]"')

if len(sys.argv) < 2:
    sys.exit(__doc__)

url = sys.argv[1]
out = sys.argv[2] if len(sys.argv) > 2 else "qr.png"
qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, box_size=20, border=4)
qr.add_data(url)
qr.make(fit=True)
qr.make_image(fill_color="black", back_color="white").save(out)
print(f"Wrote {out} -> {url}")
