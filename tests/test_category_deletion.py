import unittest
from unittest import mock

from backend.infrastructure.database import Issue
from backend.services import markdown_knowledge
from backend.services.document_upload import import_document
from tests import test_workbench as fixtures


class CategoryDeletionTests(unittest.TestCase):
    setUp=fixtures.WorkbenchTests.setUp
    call=fixtures.WorkbenchTests.call
    good=fixtures.WorkbenchTests.good
    parsed=fixtures.WorkbenchTests.parsed
    dash=fixtures.WorkbenchTests.dash
    doc=fixtures.WorkbenchTests.doc

    def category(self,name='采购资料'):
        return self.parsed('proc','POST','/api/knowledge/categories',{'name':name,'group':'测试分类'})['id']

    def preview(self,category):
        return self.parsed('proc','GET',f'/api/knowledge/categories/{category}/deletion-preview')

    def delete(self,category,preview):
        return self.call('proc','DELETE',f'/api/knowledge/categories/{category}',{'confirmed':True,'revision':preview['revision']})

    def test_delete_category_covers_private_and_archived_docs_preserving_versions(self):
        category=self.category()
        first=self.doc('policy',{},'公开资料',collection=category)
        second=self.doc('policy',{},'已归档内部资料',collection=category,visibility='admin')
        self.good('proc','POST',f'/api/knowledge/{second}/state',{'rev':1,'active':False})
        untouched=self.doc('policy',{},'其他分类资料',collection='office-printers')
        preview=self.preview(category)
        self.assertEqual(preview['count'],2)
        self.assertEqual(self.delete(category,preview).json()['removed'],2)
        self.assertEqual({doc['id'] for doc in self.dash('proc')['kb']},{untouched})
        self.assertNotIn(category,[row['id'] for row in self.dash('proc')['knowledgeCategories']])
        async def check():
            store=self.client.app.state.store
            self.assertEqual(store.doc('org1',{'id':first,'rev':1})['title'],'公开资料')
            self.assertEqual(store.doc('org1',{'id':second,'rev':1})['title'],'已归档内部资料')
            self.assertNotIn(first,{ref['id'] for ref in store.knowledge_refs('org1')})
        self.client.portal.call(check)

    def test_confirmation_permissions_and_org_isolation(self):
        category=self.category()
        doc=self.doc('policy',{},'本组织资料',collection=category)
        preview=self.preview(category)
        path=f'/api/knowledge/categories/{category}'
        body={'confirmed':True,'revision':preview['revision']}
        for account in ('buyer','review','admin','outside'):
            self.assertEqual(self.call(account,'DELETE',path,body).status_code,403)
        for payload in ({},{'revision':preview['revision']},{**body,'confirmed':False}):
            self.assertEqual(self.call('proc','DELETE',path,payload).status_code,422)
        async def foreign_data():
            store=self.client.app.state.store
            store.execute('INSERT INTO knowledge_categories VALUES(?,?,?,?)','org2',category,'其他组织分类','测试分类')
            row=store.one('SELECT * FROM knowledge WHERE org=? AND id=?','org1',doc)
            store.execute('INSERT INTO knowledge VALUES(?,?,?,?,?)','org2',doc,1,1,row['data'])
        self.client.portal.call(foreign_data)
        self.assertEqual(self.delete(category,preview).status_code,200)
        async def check():
            store=self.client.app.state.store
            self.assertEqual(len(store.docs('org2')),1)
            self.assertIsNotNone(store.knowledge_category('org2',category))
        self.client.portal.call(check)

    def test_builtin_and_empty_categories_stay_deleted_and_names_can_be_reused(self):
        builtin='office-printers'
        self.doc('policy',{},'预置分类资料',collection=builtin)
        self.assertEqual(self.delete(builtin,self.preview(builtin)).status_code,200)
        self.assertNotIn(builtin,[row['id'] for row in self.dash('proc')['knowledgeCategories']])
        self.assertEqual(self.call('proc','GET',f'/api/knowledge/categories/{builtin}/deletion-preview').status_code,404)
        category=self.category('空分类')
        self.assertEqual(self.delete(category,self.preview(category)).json()['removed'],0)
        self.assertNotEqual(self.category('空分类'),category)
        self.assertEqual(self.doc('policy',{},'新分类资料',collection=self.category('新分类'))[:3],'KB-')

    def test_general_and_other_sections_can_be_deleted(self):
        self.doc('policy',{},'通用制度')
        self.doc('supplier',fixtures.supplier_meta('资料甲','A'),'未分类供应商')
        for category in ('general','other'):
            self.assertEqual(self.delete(category,self.preview(category)).json()['removed'],1)
        dashboard=self.dash('proc')
        self.assertEqual(dashboard['kb'],[])
        self.assertEqual(set(dashboard['removedKnowledgeCategories']),{'general','other'})

    def test_new_documents_after_preview_require_a_new_confirmation(self):
        category=self.category()
        first=self.doc('policy',{},'旧资料',collection=category)
        preview=self.preview(category)
        second=self.doc('policy',{},'新增资料',collection=category)
        self.assertEqual(self.delete(category,preview).status_code,409)
        self.assertEqual({doc['id'] for doc in self.dash('proc')['kb']},{first,second})
        self.assertEqual(self.delete(category,self.preview(category)).json()['removed'],2)

    def test_import_cannot_recreate_a_category_deleted_during_embedding(self):
        category=self.category()
        original=markdown_knowledge.index_documents
        async def deleting_index(store,models,org,docs,version,**kwargs):
            index=await original(store,models,org,docs,version,**kwargs)
            preview,_=store.category_deletion_snapshot(org,category)
            store.remove_knowledge_category({'id':'proc','org':'org1'},category,preview['revision'])
            return index
        async def run():
            with mock.patch.object(markdown_knowledge,'index_documents',side_effect=deleting_index):
                with self.assertRaises(Issue) as raised:
                    await import_document(self.client.app.state.store,self.client.app.state.core.models,'org1',
                        filename='资料.txt',content='采购资料与规则。'.encode(),category_id=category)
                self.assertEqual(raised.exception.status,409)
        self.client.portal.call(run)
        self.assertEqual(self.dash('proc')['kb'],[])


if __name__=='__main__':
    unittest.main()
