"""Copy an uploaded stream with bounded reads and incremental SHA-256."""
import hashlib
import os

def copy_upload(source,target,max_bytes=0):
    digest=hashlib.sha256();size=0;created=False
    try:
        with target.open('xb') as out:
            created=True;target.chmod(0o600)
            while data:=source.read(65536):
                size+=len(data)
                if max_bytes and size>max_bytes:raise ValueError('upload_size_limit')
                out.write(data);digest.update(data)
            if not size:raise ValueError('upload_empty')
            out.flush();os.fsync(out.fileno())
        return digest.hexdigest(),size
    except BaseException:
        if created:target.unlink(missing_ok=True)
        raise


def read_upload(source,max_bytes=0):
    """Parsers need bytes; transport reads enforce the configured cap."""
    import io
    output=io.BytesIO();size=0
    while part:=source.read(65536):
        size+=len(part)
        if max_bytes and size>max_bytes:raise ValueError('upload_size_limit')
        output.write(part)
    return output.getvalue()
