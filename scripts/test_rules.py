import copy
from pathlib import Path
import unittest
import rules as r

class RoutingTests(unittest.TestCase):
    def test_real_lists_and_priority(self):
        docs={f:r.parse((r.ROOT/f).read_text()) for f in r.FILES}
        r.check(docs)
        def route(host):
            host=host.lower().rstrip('.')
            for file in ('global-direct.list','explicit-proxy.list','cn-services.list'):
                if any(host==d if k=='full' else r.within(host,d) for k,d in r.all_rules(docs[file])): return file
            return None
        for host in ('mesu.apple.com','officecdn.microsoft.com','dl.steam.clngaa.com'):
            self.assertEqual(route(host),'global-direct.list')
        for host in ('chatgpt.com','raw.githubusercontent.com','www.youtube.com','steamcommunity.com','WWW.GOOGLE.COM.','clientservices.googleapis.com','update.googleapis.com'):
            self.assertEqual(route(host),'explicit-proxy.list')
        self.assertEqual(route('api.bilibili.com'),'cn-services.list')
        for host in ('wetv.qq.com','evilbilibili.com','google.com.evil.net','customer.akamaized.net','random.livekit.cloud','icloud.com','store.steampowered.com'):
            self.assertIsNone(route(host))
        for doc in docs.values():
            self.assertEqual(r.parse(r.render(doc)),doc)

    def test_conflict_semantics(self):
        self.assertTrue(r.overlap(('domain','qq.com'),('full','wetv.qq.com')))
        self.assertFalse(r.overlap(('full','qq.com'),('full','wetv.qq.com')))
        self.assertFalse(r.overlap(('domain','qq.com'),('domain','notqq.com')))
        a=r.ListFile([], 'a'*40,[r.Group('a',rules=[('domain','qq.com')])])
        c=r.ListFile([], 'a'*40,[r.Group('b',rules=[('full','wetv.qq.com')])])
        with self.assertRaises(ValueError): r.check({'a':a,'b':c})
        with self.assertRaises(ValueError): r.check({'youtube.list':a,'cn-services.list':c})
        r.check({'youtube.list':a,'explicit-proxy.list':c})

    def test_service_proxy_lists(self):
        docs={f:r.parse((r.ROOT/f).read_text()) for f in r.FILES}
        explicit_groups={g.name:g for g in docs['explicit-proxy.list'].groups}
        expected_groups={
            'youtube.list':'YouTube',
            'x.list':'X / Twitter',
            'chatgpt.list':'ChatGPT、OpenAI API 与 Sora',
            'claude.list':'Claude',
            'gemini.list':'Gemini、AI Studio 与 NotebookLM',
        }
        self.assertEqual(set(r.SERVICE_PROXY_FILES),set(expected_groups))
        for filename,group_name in expected_groups.items():
            doc=docs[filename]
            self.assertEqual(len(doc.groups),1)
            group=doc.groups[0]
            self.assertEqual(group.name,group_name)
            self.assertEqual(group.mode,'full')
            self.assertEqual(group.sources,explicit_groups[group_name].sources)
            self.assertTrue(group.rules)

    def test_upstream_filters_affiliation_and_cycles(self):
        source=r.Source({'a':'include:b @cn @-!cn','b':'include:c','c':'one.cn @cn &alias\ntwo.com @cn @!cn\nthree.com'})
        self.assertEqual({x[1] for x in source.resolve('a')},{'one.cn'})
        self.assertEqual({x[1] for x in source.resolve('alias')},{'one.cn'})
        with self.assertRaises(ValueError): r.Source({'a':'include:b','b':'include:a'}).resolve('a')
        with self.assertRaises(ValueError): source.resolve('missing')

    def test_delta_does_not_import_old_excluded_domains(self):
        old=r.Source({'x':'example.com\nold-unselected.net'})
        new=r.Source({'x':'example.com\nold-unselected.net\nnew-service.net\nforeign.net @!cn\nads.net @ads\ncloudfront.net'})
        doc=r.ListFile([], 'a'*40,[r.Group('x',rules=[('domain','example.com')],sources=['x'],mode='delta')])
        changes,skipped=r.update(doc,old,new,'b'*40,'DIRECT')
        self.assertEqual(set(r.all_rules(doc)),{('domain','example.com'),('domain','new-service.net')})
        self.assertEqual(doc.revision,'b'*40)
        # Repeated updates are stable even if the saved baseline is older than the fetched source.
        again=copy.deepcopy(doc)
        changes,_=r.update(again,old,new,'b'*40,'DIRECT')
        self.assertEqual(changes,[])

    def test_maintain_removal_and_attribute_change(self):
        old=r.Source({'x':'example.com\nremoved.com'})
        new=r.Source({'x':'example.com\nfull:overseas.example.com @!cn\nnew.net'})
        doc=r.ListFile([], 'a'*40,[r.Group('x',rules=[('full','www.example.com'),('domain','removed.com')],sources=['x'])])
        changes,_=r.update(doc,old,new,'b'*40,'DIRECT')
        self.assertEqual(r.all_rules(doc),[('full','www.example.com')])
        self.assertEqual(len(changes),1)
        doc.groups[0].rules=[('domain','example.com')]
        r.update(doc,old,new,'b'*40,'DIRECT')
        self.assertEqual(r.all_rules(doc),[])

    def test_full_mode_backfills_upgrades_and_skips_reserved(self):
        old=r.Source({'x':'example.com\nfull:example.com\nunblocked.com @cn\nreserved.com'})
        new=r.Source({'x':'example.com\nfull:sub.example.com\nunblocked.com\nreserved.com\nads.net @ads\ngoogleapis.com'})
        doc=r.ListFile([], 'a'*40,[r.Group('x',rules=[('full','example.com')],sources=['x'],mode='full')])
        changes,_=r.update(doc,old,new,'b'*40,'PROXY',reserved=[('domain','reserved.com')])
        self.assertEqual(set(r.all_rules(doc)),{('domain','example.com'),('domain','unblocked.com')})
        self.assertEqual(doc.revision,'b'*40)
        self.assertTrue(any('Remove x: `DOMAIN,example.com`' in c for c in changes))
        again=copy.deepcopy(doc)
        changes,_=r.update(again,old,new,'b'*40,'PROXY',reserved=[('domain','reserved.com')])
        self.assertEqual(changes,[])

    def test_ads_list_valid_and_safe(self):
        docs={f:r.parse((r.ROOT/f).read_text()) for f in r.FILES}
        ads_doc=r.parse((r.ROOT/r.ADS_FILE).read_text(),require_upstream=False)
        r.check_ads(ads_doc,docs)
        self.assertEqual(r.parse(r.render(ads_doc),require_upstream=False),ads_doc)
        ads_rules=r.all_rules(ads_doc)
        def matches_ads(host):
            host=host.lower().rstrip('.')
            return any(host==d if k=='full' else r.within(host,d) for k,d in ads_rules)
        for ad_host in (
            'googleads.g.doubleclick.net','api3.4dvertible.com','prod-e.axon.ai',
            'cached-ad-a.fyber.com','cdn.chinaliftoff-creatives.io','sdkc.vervegroupinc.net',
            'braze-images.com','api-access.pangolin-sdk-toutiao1.com','p4-lm.adukwai.com','pro.bugly.qq.com',
            'imasdk.googleapis.com','x.everestop.io','pok.mintegral.net','api2.deepinstall.com','idfa2.shuzilm.cn',
            'ep7.facebook.com','himpressions.aflink.com','ingest.sk-diagnostics.com',
            'x.blueduckredapple.com',
            'x.thecatmachine.com','www.app-ads-services.com','www.googletagmanager.com',
            'ads-api.x.com','sdk-02.moengage.com','rmonitor.qq.com',
            'metrics-config.icloud.com','o4509435264499712.ingest.de.sentry.io',
        ):
            self.assertTrue(matches_ads(ad_host),f'Expected {ad_host} to match {r.ADS_FILE}')
        for safe_host in (
            'grindr.mobi','cdns.grindr.com','mesu.apple.com','amp-api.fitness.apple.com',
            'www.youtube.com','x.com','www.google.com','weixin.qq.com','www.baidu.com',
            'app.10010.com','www.taobao.com','clientservices.googleapis.com','update.googleapis.com',
        ):
            self.assertFalse(matches_ads(safe_host),f'Expected {safe_host} NOT to match {r.ADS_FILE}')

    def test_ads_conflict_semantics(self):
        direct=r.ListFile([], 'a'*40,[r.Group('d',rules=[('full','mesu.apple.com')])])
        cn=r.ListFile([], 'a'*40,[r.Group('c',rules=[('domain','baidu.com'),('domain','weixin.qq.com')])])
        routing={'global-direct.list':direct,'cn-services.list':cn}
        # Narrower ad subdomain under a broad cn-services parent is allowed.
        ok_ads=r.ListFile([],'',[r.Group('a',rules=[('domain','mobads.baidu.com')])])
        r.check_ads(ok_ads,routing)
        # Internal overlap inside ads.list is rejected.
        dup_ads=r.ListFile([],'',[r.Group('a',rules=[('domain','doubleclick.net'),('full','googleads.g.doubleclick.net')])])
        with self.assertRaises(ValueError): r.check_ads(dup_ads,routing)
        # Any overlap with global-direct.list is rejected.
        direct_hit=r.ListFile([],'',[r.Group('a',rules=[('domain','apple.com')])])
        with self.assertRaises(ValueError): r.check_ads(direct_hit,routing)
        # Equal or broader rule swallowing a routing list is rejected.
        swallow_same=r.ListFile([],'',[r.Group('a',rules=[('domain','baidu.com')])])
        with self.assertRaises(ValueError): r.check_ads(swallow_same,routing)
        swallow_parent=r.ListFile([],'',[r.Group('a',rules=[('domain','qq.com')])])
        with self.assertRaises(ValueError): r.check_ads(swallow_parent,routing)

if __name__=='__main__': unittest.main()
