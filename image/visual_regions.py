"""Image-derived region proposals for controls without OCR labels; no gold boxes."""
import io
from PIL import Image


def regions(raw, ocr, limit=12):
    with Image.open(io.BytesIO(raw)) as original:
        width, height = original.size
        image = original.convert('RGB')
        image.thumbnail((320, 320))
    w, h = image.size
    pixels = [(r//32, g//32, b//32) for r,g,b in image.getdata()]
    seen = bytearray(w*h)
    found = []
    for first in range(w*h):
        if seen[first]:
            continue
        seen[first] = 1
        queue = [first]
        colour = pixels[first]
        x0 = x1 = first%w
        y0 = y1 = first//w
        for index in queue:
            x, y = index%w, index//w
            x0, x1, y0, y1 = min(x0,x), max(x1,x), min(y0,y), max(y1,y)
            adjacent = []
            if x: adjacent.append(index-1)
            if x+1<w: adjacent.append(index+1)
            if y: adjacent.append(index-w)
            if y+1<h: adjacent.append(index+w)
            for other in adjacent:
                if not seen[other] and pixels[other] == colour:
                    seen[other] = 1
                    queue.append(other)
        area = (x1-x0+1)*(y1-y0+1)
        if not (6 <= x1-x0 <= w*.7 and 6 <= y1-y0 <= h*.4 and 80 <= area <= w*h*.15 and len(queue)/area >= .70):
            continue
        box = [int(x0*width/w), int(y0*height/h), int((x1+1)*width/w), int((y1+1)*height/h)]
        # Text controls already have a more precise OCR proposal.
        if any(box[0] <= (c['box'][0]+c['box'][2])/2 <= box[2] and box[1] <= (c['box'][1]+c['box'][3])/2 <= box[3] for c in ocr):
            continue
        found.append(dict(id=f'region_{len(found)}', text='Unlabelled visual control/region', box=box))
    found.sort(key=lambda c:(c['box'][2]-c['box'][0])*(c['box'][3]-c['box'][1]))
    return found[:limit]
