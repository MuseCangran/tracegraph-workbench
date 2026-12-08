"""Known-content synthetic fixtures, CC0; no real model or copyrighted document."""
from pathlib import Path
from PIL import Image,ImageDraw,ImageFont
root=Path(__file__).parent
font=ImageFont.truetype('/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf',28)
image=Image.new('RGB',(720,240),'white');draw=ImageDraw.Draw(image)
for x,label in [(20,'Pump'),(270,'Valve'),(520,'Tank')]:
    draw.rectangle((x,70,x+180,165),outline='navy',width=3);draw.text((x+25,95),label,font=font,fill='black')
for x in [200,450]:
    draw.line((x,118,x+70,118),fill='black',width=4);draw.polygon([(x+70,118),(x+55,108),(x+55,128)],fill='black')
image.save(root/'flow.png')
image=Image.new('RGB',(720,240),'white');draw=ImageDraw.Draw(image)
draw.text((30,25),'Synthetic latency (ms)',font=font,fill='black')
draw.text((30,90),'A',font=font,fill='black');draw.rectangle((90,90,290,125),fill='navy');draw.text((310,90),'10',font=font,fill='black')
draw.text((30,155),'B',font=font,fill='black');draw.rectangle((90,155,490,190),fill='teal');draw.text((510,155),'20',font=font,fill='black')
image.save(root/'latency.png')
Image.new('RGB',(20,20),'gray').save(root/'unreadable.png')
