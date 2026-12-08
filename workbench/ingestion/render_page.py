"""One bounded CPU page render, invoked in a dedicated child process."""
import argparse
import pypdfium2 as pdfium


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('source');parser.add_argument('output')
    parser.add_argument('--page',type=int,required=True)
    parser.add_argument('--scale',type=float,default=1.5)
    parser.add_argument('--max-pixels',type=int,default=40000000)
    args=parser.parse_args()
    with pdfium.PdfDocument(args.source) as document:
        page=document[args.page-1]
        w,h=page.get_size()
        if w*h*args.scale**2 > args.max_pixels: raise ValueError('render_pixel_limit')
        bitmap=page.render(scale=args.scale)
        bitmap.to_pil().save(args.output,format='PNG')
        bitmap.close();page.close()


if __name__=='__main__': main()
