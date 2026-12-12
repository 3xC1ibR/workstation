import importlib.util
import io
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
import struct
import zipfile

import ingest_links as ingest
import chromium_sync as chrome


class CanonicalizationTests(unittest.TestCase):
    def test_tracking_and_cross_source_duplicate(self):
        self.assertEqual(ingest.canonicalize('https://WWW.Example.org/essay?utm_source=phone&b=2&a=1#paragraph')[0], 'https://example.org/essay?a=1&b=2')
    def test_semantic_queries_and_case_survive(self):
        for raw in ['https://example.org/Case?s=robot&source=archive','https://example.org/?tag=b&tag=a','https://news.ycombinator.com/item?id=12345','https://example.org/#/route']:
            self.assertEqual(ingest.canonicalize(raw)[0],raw)
    def test_resource_identity_is_not_merged(self):
        self.assertNotEqual(ingest.canonicalize('https://example.org/a')[0],ingest.canonicalize('https://example.org/a/')[0])
        self.assertNotEqual(ingest.canonicalize('https://news.ycombinator.com/item?id=1')[0],ingest.canonicalize('https://news.ycombinator.com/item?id=2')[0])
        self.assertEqual(ingest.canonicalize('https://example.org:80/a')[0],'https://example.org:80/a')
        self.assertEqual(ingest.canonicalize('http://example.org:443/a')[0],'http://example.org:443/a')
        self.assertNotEqual(ingest.canonicalize('http://example.org/a')[0],ingest.canonicalize('https://example.org/a')[0])
    def test_filters_and_redirection(self):
        cases={'https://google.com/search?q=agents':'search_query','http://127.0.0.1:8000':'local_address','https://accounts.google.com/ServiceLogin':'authentication','https://example.org/signin':'authentication','https://example.org?access_token=redacted':'credential_url','https://example.org/orders/123':'transaction_page','about:blank':'blank_or_browser_page','https://example.org/404':'error_page'}
        for raw,category in cases.items():
            with self.subTest(category=category):self.assertEqual(ingest.canonicalize(raw),(None,category))
        self.assertEqual(ingest.canonicalize('https://google.com/url?q=https%3A%2F%2Fexample.org%2Fessay')[0],'https://example.org/essay')
        self.assertEqual(ingest.canonicalize('https://google.com/search/?q=agents')[1],'search_query')
        self.assertEqual(ingest.canonicalize('https://example.org/order/123')[1],'transaction_page')
        self.assertEqual(ingest.canonicalize('https://example.org/checkout.php')[1],'transaction_page')
        self.assertIsNone(ingest.canonicalize('https://example.org/docs/oauth/example')[1])
    def test_platform_identity(self):
        self.assertEqual(ingest.canonicalize('https://youtu.be/abc?si=123')[0],'https://youtube.com/watch?v=abc')
        self.assertEqual(ingest.canonicalize('https://arxiv.org/pdf/2401.12345.pdf')[0],'https://arxiv.org/abs/2401.12345')


class IncrementalTests(unittest.TestCase):
    def test_safari_folders_zip_and_history_exclusion(self):
        document='''<!DOCTYPE NETSCAPE-Bookmark-file-1><H1>Bookmarks</H1>
        <DT><H3>Favorites</H3><DL><p>
        <DT><H3>To export ipad</H3><DL><p><DT><A HREF="https://example.org/ipad">iPad</A></DL><p>
        <DT><H3>to export</H3><DL><p><DT><A HREF="https://example.org/phone">Phone</A></DL><p>
        <DT><A HREF="https://example.org/home">Home</A></DL><p>
        <DT><H3>Reading List</H3><DL><p><DT><A HREF="https://example.org/reading">Reading</A></DL><p>'''
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);html=root/'Bookmarks.html';html.write_text(document)
            rows=list(ingest.records(str(html)))
            self.assertEqual([r[5]['folder_path'] for r in rows],['Favorites / To export ipad','Favorites / to export','Favorites','Reading List'])
            selected=list(ingest.records(str(html),['TO EXPORT','to export ipad']))
            self.assertEqual(len(selected),2)
            self.assertEqual(selected[0][5]['source_tags'],['bookmark_folder:Favorites / To export ipad'])
            archive=root/'Safari Export.zip'
            with zipfile.ZipFile(archive,'w') as z:
                z.writestr('Safari Export/Bookmarks.html',document)
                z.writestr('Safari Export/History.json','https://example.org/forbidden-history')
            zipped=list(ingest.records(str(archive)))
            self.assertEqual(len(zipped),4)
            self.assertTrue(all('forbidden-history' not in r[2] for r in zipped))
            with self.assertRaisesRegex(ValueError,'browsing history'):list(ingest.records(str(root/'History.json')))
            with ingest.connect(root/'bank.sqlite3') as db:
                first=ingest.ingest(db,[str(html)])
                second=ingest.ingest(db,[str(html)])
                self.assertEqual(first['new_links'],4)
                self.assertEqual(second,{'observations':4,'already_imported':4})
                self.assertEqual(db.execute("SELECT json_extract(metadata,'$.folder_path') FROM occurrences WHERE source_locator='0'").fetchone()[0],'Favorites / To export ipad')

    def test_text_html_sqlite_idempotency_and_fts(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);text=root/'tabs.txt';export=root/'ReadingList.html';source=root/'source.db'
            text.write_text('https://example.org/essay?utm_source=test\nhttps://google.com/search?q=noise\nhttps://example.org/essay\n')
            export.write_text('<DL><DT><A HREF="https://example.org/essay">Agent memory</A><DT><A HREF="https://example.org/second">Second</A></DL>')
            with sqlite3.connect(source) as source_db:
                source_db.execute('CREATE TABLE urls (id INTEGER, url TEXT, title TEXT, description TEXT, deleted INTEGER)')
                source_db.execute('INSERT INTO urls VALUES (1,?,?,?,?)',('https://example.org/essay','Agent memory and provenance','A useful saved snippet',1))
            with ingest.connect(root/'bank.sqlite3') as db:
                first=ingest.ingest(db,list(map(str,[text,export,source])))
                self.assertEqual(first['new_links'],2)
                self.assertEqual(first['filtered:search_query'],1)
                self.assertEqual(db.execute('SELECT count(*) FROM occurrences').fetchone()[0],6)
                second=ingest.ingest(db,list(map(str,[text,export,source])))
                self.assertEqual(second['already_imported'],6)
                self.assertEqual(db.execute('SELECT count(*) FROM occurrences').fetchone()[0],6)
                self.assertEqual(db.execute("SELECT count(*) FROM links_fts WHERE links_fts MATCH 'provenance'").fetchone()[0],1)
                row=db.execute("SELECT * FROM links WHERE title LIKE '%provenance%'").fetchone()
                self.assertEqual(row['evidence_basis'],'saved_metadata')
                source_db=sqlite3.connect(source)
                source_db.execute("UPDATE urls SET description='A useful saved snippet with fresh evidence'")
                source_db.commit();source_db.close()
                refresh=ingest.ingest(db,[str(source)])
                self.assertEqual(refresh['already_imported'],1)
                self.assertEqual(refresh['refreshed_metadata'],1)
                self.assertEqual(db.execute("SELECT count(*) FROM links_fts WHERE links_fts MATCH 'fresh'").fetchone()[0],1)
                db.execute("UPDATE links SET idea_hook='mechanistic interpretability' WHERE id=?",(row['id'],))
                self.assertEqual(db.execute("SELECT count(*) FROM links_fts WHERE links_fts MATCH 'mechanistic'").fetchone()[0],1)
                db.execute('DELETE FROM occurrences WHERE link_id=?',(row['id'],))
                db.execute('DELETE FROM links WHERE id=?',(row['id'],))
                self.assertEqual(db.execute("SELECT count(*) FROM links_fts WHERE links_fts MATCH 'mechanistic'").fetchone()[0],0)
    def test_pasted_safari_multiple_urls(self):
        old=ingest.sys.stdin
        try:
            ingest.sys.stdin=io.StringIO('https://example.org/a\thttps://example.org/b\n')
            self.assertEqual(len(list(ingest.records('-'))),2)
        finally:ingest.sys.stdin=old


class ChromiumRecoveryTests(unittest.TestCase):
    @staticmethod
    def integer(n):
        out=bytearray()
        while n>=128:out.append((n&127)|128);n>>=7
        out.append(n);return bytes(out)
    @classmethod
    def value(cls,b):return cls.integer(len(b))+b
    @staticmethod
    def log_record(data):return struct.pack('<IHB',chrome.masked_crc(b'\x01'+data),len(data),1)+data
    @classmethod
    def table(cls,key,value,sequence=1,kind=1):
        internal=key+((sequence<<8)|kind).to_bytes(8,'little')
        def entries(k,v):return b'\x00'+cls.integer(len(k))+cls.integer(len(v))+k+v+struct.pack('<II',0,1)
        def block(b):return b+b'\x00'+struct.pack('<I',chrome.masked_crc(b+b'\x00'))
        data=entries(internal,value);data_block=block(data)
        handle=cls.integer(0)+cls.integer(len(data))
        index=entries(internal,handle);index_block=block(index)
        footer=(b'\x00\x00'+cls.integer(len(data_block))+cls.integer(len(index))).ljust(40,b'\x00')+(0xDB4775248B80FB57).to_bytes(8,'little')
        return data_block+index_block+footer
    def test_manifest_active_set_tombstone_and_wal(self):
        url=b'https://example.org/essay';key=b'A-reading_list-dt-'+url
        value=b'\x0a'+self.value(url)+b'\x12\x05Title\x1a'+self.value(url)
        old=self.table(key,value)
        active=self.table(key,b'',sequence=2,kind=0)
        # Only table 2 is active; obsolete table 1 must never resurrect a record.
        edit=b'\x02\x03\x07\x00\x02'+self.integer(len(active))+b'\x00\x00'
        files={'CURRENT':b'MANIFEST-1\n','MANIFEST-1':self.log_record(edit),'000001.ldb':old,'000002.ldb':active}
        self.assertEqual(list(chrome.reading_list(chrome.current_records(files))),[])
        batch=struct.pack('<QI',3,1)+b'\x01'+self.value(key)+self.value(value)
        files['000003.log']=self.log_record(batch)
        self.assertEqual(list(chrome.reading_list(chrome.current_records(files)))[0]['title'],'Title')
        deletion=struct.pack('<QI',4,1)+b'\x00'+self.value(key)
        files['000003.log']+=self.log_record(deletion)
        self.assertEqual(list(chrome.reading_list(chrome.current_records(files))),[])
        broken=bytearray(files['000003.log']);broken[10]^=1
        files['000003.log']=bytes(broken)
        with self.assertRaisesRegex(ValueError,'checksum'):chrome.current_records(files)
    def test_positive_protobuf_snappy_and_batch(self):chrome.self_test()

if __name__=='__main__':unittest.main()
