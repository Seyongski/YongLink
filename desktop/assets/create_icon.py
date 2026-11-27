"""Original YongLink brand mark; generate Windows multi-resolution icon."""
from PIL import Image, ImageDraw
from pathlib import Path

def make():
    im=Image.new("RGBA",(512,512))
    d=ImageDraw.Draw(im)
    d.rounded_rectangle((20,20,492,492),radius=108,fill="#101B30",outline="#354860",width=10)
    # Two interlocking rounded links, diagonal, in a distinct blue/cyan palette.
    for x,y,color in [(157,279,"#38BDF8"),(285,151,"#7DD3FC")]:
        link=Image.new("RGBA",(240,132))
        ld=ImageDraw.Draw(link)
        ld.rounded_rectangle((12,12,228,120),radius=54,outline=color,width=30)
        link=link.rotate(45,Image.Resampling.BICUBIC,expand=True)
        im.alpha_composite(link,(x-link.width//2+30,y-link.height//2+40))
    # Joining stroke keeps the mark readable at 16px.
    d=ImageDraw.Draw(im)
    d.line((214,298,298,214),fill="#38BDF8",width=30)
    d.ellipse((199,283,229,313),fill="#38BDF8");d.ellipse((283,199,313,229),fill="#38BDF8")
    return im

if __name__=="__main__":
    make().save(Path(__file__).with_name("YongLink.ico"),sizes=[(16,16),(24,24),(32,32),(48,48),(64,64),(128,128),(256,256)])
