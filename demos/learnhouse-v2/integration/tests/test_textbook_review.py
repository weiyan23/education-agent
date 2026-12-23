"""Offline tests for the teacher review rules, with synthetic matching input."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'upstream/learnhouse/apps/api/src/education'))
import textbook_review as review


class ReviewTests(unittest.TestCase):
    def setUp(self):
        self.book = dict(title='测试',start=1,end=2,chapters=[
            dict(title='第一章',start=1,end=1),dict(title='第二章',start=2,end=2)],
            pages=[dict(page=i,paragraphs=[dict(number=1,text='条件判断')]) for i in (1,2)],items=[])
        self.rows=self.book['items']
        self.points=[]
        for i in range(46):
            item=review.locate(self.book,dict(name=f'知识点{i}',description='说明',quote='判断',
                                              page=1 if i<42 else 2,paragraph=1))
            self.rows.append(item)
            self.points.append(dict(id=str(i),code=f'point.{i}',label=item['name']))
        review.suggest(self.book,self.points,{})

    def test_cross_page_filter_never_expands(self):
        ids=[self.rows[i]['id'] for i in (0,21,41)]
        self.assertEqual([r['id'] for r in review.eligible(self.rows,dict(ids=ids,chapter=1))],ids)
        with self.assertRaises(ValueError):
            review.eligible(self.rows,dict(ids=ids,chapter=2))
        with self.assertRaises(ValueError):
            review.eligible(self.rows,dict(ids=[]))
        self.assertEqual(len(review.eligible(self.rows,dict(chapter=1,q='点4'))),3)
        self.assertEqual(len(review.eligible(self.rows,dict(chapter=1))),42)
        self.assertEqual(len(review.eligible(self.rows,{})),46)

    def test_exclusions(self):
        self.rows[0]['verified']=False
        self.rows[1]['name']='新增'
        self.rows[2]['name']=self.rows[3]['name']
        self.points.append(dict(self.points[4],id='other'))
        self.rows[5]['status']='confirmed'
        self.rows[6]['status']='removed'
        review.suggest(self.book,self.points,{})
        self.assertEqual(review.eligible(self.rows,{}),self.rows[7:])
        with self.assertRaises(ValueError):
            review.modify(self.book,dict(action='remove',id=self.rows[5]['id']))

    def test_locations_and_merge(self):
        item=self.rows[0]
        review.modify(self.book,dict(item,action='edit',quote='没有这句话'))
        self.assertFalse(item['verified'])
        review.modify(self.book,dict(item,action='edit',quote='条件',verified=True))
        self.assertTrue(item['verified'])
        review.modify(self.book,dict(action='merge',id=item['id'],target_id=self.rows[1]['id']))
        self.assertEqual(self.rows[1]['aliases'],['知识点0'])
        self.assertEqual(item['status'],'removed')
        self.assertEqual(len(self.points),46)

    def test_unverified_requires_correction_or_explicit_review(self):
        row = self.rows[0]
        row["verified"] = False
        data = {k: row[k] for k in ("id", "name", "description", "page", "paragraph", "quote")}
        review.modify(self.book, dict(data, action="edit", verified=True))
        review.suggest(self.book, self.points, {})
        self.assertFalse(row["verified"])
        self.assertEqual(review.eligible(self.rows, dict(ids=[row["id"]])), [])
        with self.assertRaises(ValueError):
            review.modify(self.book, dict(data, action="edit", confirm_source=True, quote="无效出处"))
        review.modify(self.book, dict(data, action="edit", confirm_source=True))
        self.assertTrue(row["verified"])
        with self.assertRaises(ValueError):
            review.modify(self.book, dict(data, action="edit", supporting_paragraphs=[99]))
