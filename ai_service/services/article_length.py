"""Explicit output budgets; longer writing must not manufacture more evidence."""
def length_policy(profile='standard'):
    if profile == 'standard':
        return {'instruction': '全文控制在3000~6000字，严禁超过8000字',
                'common': '400~900字', 'deep': '600~1350字',
                'debate': '200~600字', 'max_tokens': 4200}
    if profile == 'extended':
        return {'instruction': '读者可见正文目标4500~6500个非空白字符（不计母稿标签与参考文献），全文严禁超过8000字；通过情景解释、证据局限、常见误读与操作示例扩展，禁止重复凑字或补造事实',
                'common': '400~650字；保持速读共享区简短，必须保留适用边界',
                'deep': '1200~1700字；速读与本区合计不超过2500汉字',
                'debate': '1200~1800字；长稿扩展放本区的证据解读与完整案例，不虚构争议',
                'max_tokens': 8000}
    raise ValueError('unknown_article_length_profile')
