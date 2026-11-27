"""Explicit Windows Authenticode signing. Certificate/key stays in Windows store or hardware provider.
No automatic certificate purchase, export, trust-store modification or password arguments.
"""
from pathlib import Path
import re
import subprocess

def signing_args(parser):
    parser.add_argument("--signtool",type=Path)
    parser.add_argument("--certificate-thumbprint",help="SHA1 selector of an authorized code-signing certificate in CurrentUser/My")
    parser.add_argument("--timestamp-url",default="https://timestamp.digicert.com")

def signer(args):
    if not args.certificate_thumbprint and not args.signtool:return None
    if not args.signtool or not args.signtool.is_file() or not args.certificate_thumbprint:
        raise SystemExit("Signing requires SignTool and an explicitly selected certificate")
    thumb=args.certificate_thumbprint.replace(" ","")
    if not re.fullmatch(r"[0-9A-Fa-f]{40}",thumb):raise SystemExit("invalid certificate selector")
    if not args.timestamp_url.startswith("https://"):raise SystemExit("HTTPS RFC3161 timestamp required")
    tool=str(args.signtool.resolve())
    def sign(path):
        path=str(Path(path).resolve(strict=True))
        subprocess.run([tool,"sign","/s","My","/sha1",thumb,"/fd","SHA256","/tr",args.timestamp_url,"/td","SHA256",path],stdin=subprocess.DEVNULL,check=True)
        subprocess.run([tool,"verify","/pa","/tw","/all",path],stdin=subprocess.DEVNULL,check=True)
    return sign
