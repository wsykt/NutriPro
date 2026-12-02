<template>
  <div class="ad-card">
    <div class="ad-head">
      <h3 class="ad-h3">书阁文牍<span class="ad-h3-en">ARTICLES</span></h3>
      <button class="ad-btn solid" @click="showArticleModal = true">+ 生成新文章</button>
    </div>

    <div v-if="articleLoading" class="ad-empty">加载中...</div>

    <div v-else class="ad-table-wrap">
      <table class="ad-table">
        <thead>
          <tr>
            <th>ID</th>
            <th>标题</th>
            <th>分类</th>
            <th>人群</th>
            <th class="ta-r">浏览</th>
            <th class="ta-r">点赞</th>
            <th class="ta-c">质量</th>
            <th class="ta-c">状态</th>
            <th class="ta-c">操作</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="article in articles" :key="article.id">
            <td class="small dim">{{ article.id }}</td>
            <td class="strong" style="max-width: 280px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;">{{ article.title }}</td>
            <td>{{ article.category || '-' }}</td>
            <td>{{ article.audience || '-' }}</td>
            <td class="ta-r">{{ article.viewsCount || 0 }}</td>
            <td class="ta-r">{{ article.likesCount || 0 }}</td>
            <td class="ta-c">
              <span v-if="article.qualityScore != null" :class="['ad-chip', scoreMeta(article.qualityScore).cls]">
                {{ article.qualityScore }}
              </span>
              <span v-else class="dim">-</span>
            </td>
            <td class="ta-c">
              <span :class="['ad-chip', statusMeta(article.status).cls]">
                {{ statusMeta(article.status).label }}
              </span>
            </td>
            <td class="ta-c">
              <div class="acts">
                <button class="ad-btn sm" @click="openReport(article)">报告</button>
                <button class="ad-btn sm" @click="openCandidates(article)">候选稿</button>
                <button class="ad-btn sm solid" @click="editArticle(article)">编辑</button>
                <!-- 撤回只对"当前公开"的文章有意义：非公开文章没有公开面可撤 -->
                <button v-if="article.status === 'published'" class="ad-btn sm red" @click="askWithdraw(article)">撤回</button>
                <button class="ad-btn sm red" @click="deleteArticle(article)">删除</button>
              </div>
            </td>
          </tr>
          <tr v-if="articles.length === 0">
            <td colspan="9" class="ad-empty">暂无文章数据</td>
          </tr>
        </tbody>
      </table>
    </div>
  </div>

  <div v-if="candidateArticle" class="ad-pop-wrap" @click.self="closeCandidates">
    <div class="ad-pop" style="width: 980px; max-width: 94vw; max-height: 90vh; overflow: auto;">
      <div class="ad-pop-head"><h3>单篇候选稿 · {{ candidateArticle.id }}</h3><button class="ad-x" :disabled="candidateBusy" @click="closeCandidates">×</button></div>
      <div style="padding: 20px;">
        <p>仅保存该篇幅的待审版本，保留当前正文。候选稿不会出现在公开展厅。</p>
        <fieldset class="candidate-foods" :disabled="candidateBusy">
          <legend>为这篇文章选择食物记录（可选，最多12条）</legend>
          <p>按实际生熟状态选择。图表使用每100克可食部数值；数据库记录的原始来源仍需审核。</p>
          <form @submit.prevent="searchCandidateFoods" class="candidate-food-search">
            <input v-model="candidateFoodQuery" aria-label="搜索图表食物" class="ad-input" maxlength="80" placeholder="输入完整名称或关键词，如：牛奶" />
            <button class="ad-btn" :disabled="candidateFoodBusy">{{ candidateFoodBusy ? '搜索中…' : '搜索食物记录' }}</button>
          </form>
          <p v-if="candidateFoodError" role="alert">{{ candidateFoodError }}</p>
          <p v-if="candidateFoodSearched && !candidateFoodBusy">找到 {{ candidateFoodTotal }} 条，显示前24条；可细化关键词。</p>
          <div class="candidate-food-results">
            <button v-for="food in candidateFoodResults" :key="food.foodId" class="ad-btn sm" type="button"
              :disabled="candidateSelectedFoods.some(row => row.foodId === food.foodId) || candidateSelectedFoods.length >= 12" @click="candidateSelectedFoods.push(food)">
              + {{ food.foodName }} · {{ food.foodCategory }} · #{{ food.foodId }}
            </button>
          </div>
          <!-- AI 推荐：只给候选，点选后才进图表（数值全来自食物库，模型只挑食物） -->
          <div class="candidate-ai" data-test="ai-suggest">
            <button class="ad-btn" type="button" :disabled="candidateBusy || suggestBusy" @click="suggestFoods">
              {{ suggestBusy ? '推荐中…' : 'AI 推荐几样' }}
            </button>
            <span v-if="suggestHint" class="candidate-ai-hint">{{ suggestHint }}</span>
            <!-- 推荐项：有多个变体时必须先选一条，系统不替你决定 -->
            <div v-if="suggestItems.length" class="candidate-ai-list">
              <div v-for="(item, index) in suggestItems" :key="index" class="candidate-ai-item"
                :data-test="`ai-item-${index}`">
                <div class="candidate-ai-title">
                  <strong>{{ item.foodName }}</strong>
                  <span v-if="item.matchType === 'contains'" class="candidate-ai-near">近似</span>
                  <span v-if="item.needsChoice" class="candidate-ai-need">需选变体</span>
                  <span v-if="item.basisMismatch" class="candidate-ai-warn">口径不一致</span>
                </div>

                <!-- 单一记录：直接一个按钮 -->
                <template v-if="!item.needsChoice">
                  <button class="ad-btn sm" type="button"
                    :disabled="isFoodSelected(item.foodId) || candidateSelectedFoods.length >= 12"
                    :title="item.reason || 'AI 推荐'"
                    :data-test="`ai-food-${item.foodId}`"
                    @click="addVariant(item, item.variants[0])">
                    + 加入对比<span v-if="variantSummary(item.variants[0])"> · {{ variantSummary(item.variants[0]) }}</span>
                  </button>
                </template>

                <!-- 多条变体：逐条列出条件与数值，人选一条 -->
                <template v-else>
                  <label v-for="v in item.variants" :key="v.foodId" class="candidate-ai-variant"
                    :data-test="`ai-variant-${v.foodId}`">
                    <input type="radio" :name="`ai-pick-${index}`" :value="v.foodId"
                      :checked="pickedVariant[index] === v.foodId"
                      :disabled="isFoodSelected(v.foodId)"
                      @change="pickedVariant[index] = v.foodId" />
                    <span class="v-name">{{ v.foodName }}</span>
                    <span v-if="v.conditions.length" class="v-cond">{{ v.conditions.join('、') }}</span>
                    <span class="v-num">{{ variantSummary(v) || '无营养数据' }}</span>
                    <span v-if="isFoodSelected(v.foodId)" class="v-picked">已选</span>
                  </label>
                  <button class="ad-btn sm" type="button"
                    :disabled="!pickedVariant[index] || candidateSelectedFoods.length >= 12"
                    :data-test="`ai-add-${index}`"
                    @click="addPickedVariant(item, index)">
                    加入所选变体
                  </button>
                </template>

                <p v-if="item.reason" class="candidate-ai-reason">{{ item.reason }}</p>
                <p v-else-if="item.reasonRemoved" class="candidate-ai-reason removed">
                  推荐理由含无法核验的营养数字，已移除
                </p>
              </div>
            </div>

            <ul v-if="suggestNotes.length" class="candidate-ai-notes" data-test="ai-notes">
              <li v-for="(note, i) in suggestNotes" :key="i">{{ note }}</li>
            </ul>
            <!-- 歧义：多个同样接近的候选，系统不猜 -->
            <div v-if="suggestAmbiguous.length" class="candidate-ai-ambig" data-test="ai-ambiguous">
              <p v-for="(amb, i) in suggestAmbiguous" :key="i">
                「{{ amb.name }}」在库里有多个同样接近的候选（{{ (amb.candidates || []).join('、') }}），
                系统不替你选，请手动搜索。
              </p>
            </div>
            <p v-if="suggestUnmatched.length" class="candidate-ai-miss">
              这些名字在食物库里没找到，未列入：{{ suggestUnmatched.join('、') }}
            </p>
            <p v-if="suggestError" role="alert">{{ suggestError }}</p>
          </div>
          <p>已选 {{ candidateSelectedFoods.length }}/12<span v-if="!candidateSelectedFoods.length">；未选时不生成每100克食物对比图</span></p>
          <div class="candidate-food-results">
            <button v-for="food in candidateSelectedFoods" :key="food.foodId" class="ad-btn sm" type="button"
              :aria-label="`移除${food.foodName}`" @click="candidateSelectedFoods = candidateSelectedFoods.filter(row => row.foodId !== food.foodId)">{{ food.foodName }} · #{{ food.foodId }} ×</button>
          </div>
          <button class="ad-btn solid" @click="generateCandidate">{{ candidateBusy ? '处理中…' : (pendingGeneration ? '重新生成（新任务，会再次调用模型）' : '生成这篇的待审候选') }}</button>
          <p>点击后调用 AI，通常需要2–5分钟。生成完成后在下方核对原稿与候选稿。</p>
          <div v-if="pendingGeneration" class="candidate-retry" data-test="pending-generation">
            <p role="status">
              已保留任务 {{ shortId(pendingGeneration.generationId) }}。已有产物时，同一任务会复用该产物。
            </p>
            <button v-if="canRetrySave" class="ad-btn solid" :disabled="candidateBusy" @click="retrySave">
              {{ candidateBusy ? '处理中…' : '使用同一任务重试' }}
            </button>
            <p v-else class="candidate-retry-warn" role="alert">
              食物选择已变化，旧任务的输入对不上（服务端会拒绝），只能重新生成。
            </p>
            <!-- 超时≠失败：任务可能仍在 AI 侧执行，给出查询与取消入口 -->
            <div class="candidate-generation-status" data-test="generation-status">
              <p v-if="generationStatusText" role="status">{{ generationStatusText }}</p>
              <button class="ad-btn sm" :disabled="generationStatusBusy" @click="refreshGenerationStatus">
                查询状态
              </button>
              <button class="ad-btn sm" :disabled="generationStatusBusy" @click="cancelGeneration">
                取消生成
              </button>
            </div>
          </div>
        </fieldset>
        <label>选择单篇试跑的 result.json <input type="file" accept=".json,application/json" :disabled="candidateBusy" @change="readCandidate" /></label>
        <p v-if="candidateError" role="alert">{{ candidateError }}</p>
        <p v-if="candidateNotice" role="status">{{ candidateNotice }}</p>
        <button class="ad-btn" :disabled="!candidatePayload || candidateBusy" @click="saveCandidate">{{ candidateBusy ? '处理中…' : '保存为待审候选' }}</button>
        <div v-if="candidatePayload"><h4>待导入母稿预览</h4><pre class="candidate-text">{{ candidatePayload.response }}</pre></div>
        <p v-if="!candidateRows.length && !candidateBusy">暂无已保存候选。</p>
        <section v-for="row in candidateRows" :key="row.id">
          <h4>候选 #{{ row.id }} · {{ candidateStateLabel(row) }} · {{ row.qualityScore }} 分</h4>
          <div v-if="row.status === 'pending_review'">
            <label>审核意见 <textarea v-model="candidateNotes[row.id]" maxlength="2000" rows="2" placeholder="记录来源、数值口径、适用人群及前后是否一致" /></label>
            <button class="ad-btn" :disabled="candidateBusy || !candidateNotes[row.id]?.trim() || row.technicalStatus !== 'passed'" @click="reviewCandidate(row, true)">审核通过（不发布）</button>
            <button class="ad-btn red" :disabled="candidateBusy || !candidateNotes[row.id]?.trim()" @click="reviewCandidate(row, false)">退回修改</button>
          </div>
          <div v-if="canPublishCandidate(row)">
            <button class="ad-btn solid" :disabled="candidateBusy" @click="publishCandidate(row)">发布上线</button>
          </div>
          <!-- 技术通过 / AI 预审 / 具名专业审核三件事分开显示。
               把三者合成一个"通过"，就等于让 AI 材料冒充专业签字。 -->
          <div class="candidate-audit" data-test="candidate-audit">
            <p data-test="audit-tech">技术检查：{{ technicalStateLabel(row) }}</p>
            <p data-test="audit-ai">AI 预审：{{ aiPrecheckSummary(row) }}</p>
            <p data-test="audit-human">具名专业审核：{{ humanApprovalSummary(row) }}</p>
            <p v-if="row.reviewedBy">审核人：{{ row.reviewedBy }} · {{ row.reviewNote }}</p>
            <details v-if="reviewLedgers[row.id]?.length" data-test="audit-ledger">
              <summary>审核留痕（{{ reviewLedgers[row.id].length }} 条）</summary>
              <ul>
                <li v-for="entry in reviewLedgers[row.id]" :key="entry.id">
                  <strong>{{ ledgerKindLabel(entry.kind) }}</strong>
                  · {{ entry.reviewer || '未知记录人' }}
                  · {{ formatPubTime(entry.reviewedAt) }}
                  <template v-if="entry.decision"> · {{ entry.decision === 'approved' ? '通过' : '退回' }}</template>
                  · 受审版本 {{ shortHash(entry.payloadHash) }}
                  <p v-if="entry.note" class="ad-muted">{{ entry.note }}</p>
                </li>
              </ul>
            </details>
          </div>
          <div class="candidate-compare"><div><h4>生成前正文</h4><pre class="candidate-text">{{ parseJsonObject(row.originalJson).content }}</pre></div><div><h4>候选正文</h4><pre class="candidate-text">{{ parseJsonObject(row.candidateJson).content }}</pre></div></div>
          <ArticleMedicalReview :report-json="row.reportJson" />
          <!-- 论断与证据：Python 的 paragraph_claim_report 一直存在，
               但管理端此前没展示 —— 看不到就等于没有。 -->
          <ArticleClaimReview :report-json="row.reportJson" />
          <!-- 逐条论断复核（docs/327 的 review_packet）。
               只展示机器核查与人工待决；医学/发布签字不在本组件产生。 -->
          <details v-if="claimPacket(row)" class="claim-packet" data-test="claim-packet">
            <summary>
              逐条论断复核（{{ claimPacket(row).items.length }} 项）· 医学/发布审核未签字
            </summary>
            <p class="ad-muted">
              医学审核与发布审批分别由具名人员留痕，程序不代签。下表是机器清单，
              不等于论断已被证据支持，也不构成可发布结论。
            </p>
            <table class="claim-packet-table">
              <thead>
                <tr><th>#</th><th>分节</th><th>原句</th><th>检查项</th><th>要人工回答</th></tr>
              </thead>
              <tbody>
                <tr v-for="(item, index) in claimPacket(row).items" :key="item.item_id || index">
                  <td>{{ Number(index) + 1 }}</td>
                  <td>{{ item.section || '—' }}</td>
                  <td class="claim-packet-text">{{ item.text || '—' }}</td>
                  <td>
                    <span class="ad-chip">{{ claimCodeLabel(item.code) }}</span>
                    <br /><span class="ad-muted">{{ item.code }}</span>
                  </td>
                  <td>
                    {{ item.question || '待人工复核' }}
                    <br /><span class="ad-muted">人工结论：{{ claimDecisionLabel(item.human_decision) }}</span>
                  </td>
                </tr>
              </tbody>
            </table>
          </details>
          <!-- 图表：读的是**候选固定的那一版证据**。阻断时只显示原因，不显示裸图。 -->
          <ArticleCandidateChart :article-id="candidateArticle.id" :candidate-id="row.id" />
          <details><summary>检查报告</summary><pre class="candidate-text">{{ row.reportJson }}</pre></details>
        </section>
        <!-- 发布历史：只追加的事件流，能回答"这篇文章被谁在什么时候改成了什么" -->
        <details v-if="publishHistory.length" class="ad-pub-history">
          <summary>发布历史（{{ publishHistory.length }} 条）</summary>
          <div v-for="p in publishHistory" :key="p.id" class="ad-pub-row">
            <p>
              <strong>{{ pubEventLabel(p.eventType) }}</strong>
              · 版本 {{ p.fromRevision ?? '?' }} → {{ p.toRevision ?? '?' }}
              · {{ p.publisherId || '未知操作人' }}
              · {{ formatPubTime(p.publishedAt) }}
            </p>
            <p v-if="p.rollbackReason" class="ad-muted">原因：{{ p.rollbackReason }}</p>
            <template v-if="rollbackTarget && rollbackTarget.id === p.id">
              <input v-model="rollbackReason" class="ad-input" maxlength="200"
                placeholder="回滚原因（必填，会记入发布历史）" aria-label="回滚原因" />
              <button class="ad-btn red" :disabled="candidateBusy || !rollbackReason.trim()"
                @click="confirmRollback(p)">确认回滚</button>
              <button class="ad-btn" :disabled="candidateBusy" @click="cancelRollback">取消</button>
            </template>
            <!-- 撤回后文章已下线，"回滚"只会改离线内容、不会重新公开，容易误解成恢复上线 -->
            <button v-else-if="candidateArticle.status !== 'withdrawn'" class="ad-btn sm"
              :disabled="candidateBusy" @click="askRollback(p)">
              回滚到此版本之前
            </button>
          </div>
        </details>
      </div>
    </div>
  </div>
  <!-- ===================== 撤回（下线）· 必须写原因 ===================== -->
  <div v-if="withdrawArticle" class="ad-pop-wrap" @click.self="cancelWithdraw">
    <div class="ad-pop" style="width: 520px; max-width: 94vw;">
      <div class="ad-pop-head">
        <h3 class="ad-h3">撤回文牍<span class="ad-h3-en">WITHDRAW</span></h3>
        <button class="ad-x" :disabled="withdrawBusy" @click="cancelWithdraw">×</button>
      </div>
      <div style="padding: 20px;">
        <p style="font-size: 13px; line-height: 1.7;">
          撤回后这篇文章会立即从公开阅读端消失（列表、详情、搜索、相关推荐），
          内容保留在管理端可预览。撤回不会让文章重新公开，恢复公开需要重新生成候选并发布。
        </p>
        <p class="dim" style="font-size: 12px;">
          {{ withdrawArticle.title }} · ID {{ withdrawArticle.id }} · 版本 {{ withdrawArticle.contentRevision ?? 0 }}
        </p>
        <label class="ad-label">撤回原因 *</label>
        <textarea v-model="withdrawReason" class="ad-input" rows="3" maxlength="200"
          aria-label="撤回原因" placeholder="说明为什么下线（必填，会记入发布历史）"></textarea>
        <p v-if="withdrawError" class="ad-err" role="alert">{{ withdrawError }}</p>
      </div>
      <div class="ad-pop-foot">
        <div></div>
        <div style="display: flex; gap: 10px;">
          <button class="ad-btn" :disabled="withdrawBusy" @click="cancelWithdraw">取消</button>
          <button class="ad-btn red" :disabled="withdrawBusy || !withdrawReason.trim()" @click="confirmWithdraw">
            {{ withdrawBusy ? '撤回中...' : '确认撤回' }}
          </button>
        </div>
      </div>
    </div>
  </div>

  <!-- ===================== 生成/编辑文章 · 无遮罩气泡弹窗 ===================== -->
  <div v-if="showArticleModal" class="ad-pop-wrap" @click.self="showArticleModal = false">
    <div class="ad-pop" style="width: 660px; max-width: 94vw;">
      <div class="ad-pop-head">
        <h3 class="ad-h3">{{ editingArticle ? '修纂文牍' : '炼制新文' }}<span class="ad-h3-en">{{ editingArticle ? 'EDIT' : 'COMPOSE' }}</span></h3>
        <button class="ad-x" @click="closeArticleModal">×</button>
      </div>

      <div style="max-height: 58vh; overflow-y: auto; padding-right: 4px;">
        <!-- 生成新文章：只需主题 + 目标人群，标题/分类/摘要/内容/标签由 AI 自动生成 -->
        <div v-if="!editingArticle" class="ad-grid2">
          <div style="grid-column: 1 / -1;">
            <label class="ad-label">文章主题 *</label>
            <input v-model="articleForm.topic" placeholder="请输入文章主题，如：孕期叶酸补充" class="ad-input" style="width: 100%;" />
            <div style="font-size: 12px; color: #8a94a6; margin-top: 6px; line-height: 1.5;">
              标题、分类、摘要、正文与标签均由 AI 自动生成（约 2~3 分钟）
            </div>
          </div>
          <div style="grid-column: 1 / -1;">
            <label class="ad-label">目标人群 *</label>
            <select v-model="articleForm.audience" class="ad-select" style="width: 100%;">
              <option value="">请选择人群</option>
              <option value="普通人群">普通人群</option>
              <option value="老年人">老年人</option>
              <option value="孕妇">孕妇</option>
              <option value="青少年">青少年</option>
              <option value="糖尿病">糖尿病</option>
              <option value="健身">健身</option>
            </select>
          </div>
        </div>

        <!-- 编辑已有文章：完整字段 -->
        <div v-else class="ad-grid2">
          <div style="grid-column: 1 / -1;">
            <label class="ad-label">文章标题 *</label>
            <input v-model="articleForm.title" placeholder="请输入文章标题" class="ad-input" style="width: 100%;" />
          </div>
          <div>
            <label class="ad-label">分类</label>
            <select v-model="articleForm.category" class="ad-select" style="width: 100%;">
              <option value="">请选择分类</option>
              <option value="营养知识">营养知识</option>
              <option value="运动健康">运动健康</option>
              <option value="疾病预防">疾病预防</option>
              <option value="生活方式">生活方式</option>
              <option value="饮食指南">饮食指南</option>
              <option value="心理健康">心理健康</option>
              <option value="老年人膳食">老年人膳食</option>
              <option value="孕期营养">孕期营养</option>
              <option value="儿童青少年健康">儿童青少年健康</option>
              <option value="糖尿病饮食">糖尿病饮食</option>
              <option value="膳食指南">膳食指南</option>
            </select>
          </div>
          <div>
            <label class="ad-label">目标人群</label>
            <select v-model="articleForm.audience" class="ad-select" style="width: 100%;">
              <option value="">请选择人群</option>
              <option value="普通人群">普通人群</option>
              <option value="老年人">老年人</option>
              <option value="孕妇">孕妇</option>
              <option value="青少年">青少年</option>
              <option value="糖尿病">糖尿病</option>
              <option value="健身">健身</option>
            </select>
          </div>
          <div style="grid-column: 1 / -1;">
            <label class="ad-label">文章主题</label>
            <input v-model="articleForm.topic" placeholder="请输入文章主题" class="ad-input" style="width: 100%;" />
          </div>
          <div style="grid-column: 1 / -1;">
            <label class="ad-label">文章摘要</label>
            <textarea v-model="articleForm.summary" rows="2" placeholder="请输入文章摘要" class="ad-input" style="width: 100%; resize: none;"></textarea>
          </div>
          <div style="grid-column: 1 / -1;">
            <label class="ad-label">文章内容</label>
            <textarea v-model="articleForm.content" rows="8" placeholder="请输入文章内容（支持Markdown格式）" class="ad-input" style="width: 100%; resize: none; line-height: 1.7;"></textarea>
          </div>
          <div style="grid-column: 1 / -1;">
            <label class="ad-label">标签（逗号分隔）</label>
            <input v-model="articleForm.tags" placeholder="请输入标签，用逗号分隔" class="ad-input" style="width: 100%;" />
          </div>
        </div>
      </div>

      <div class="ad-pop-foot">
        <div v-if="articleModalError" class="ad-err">{{ articleModalError }}</div>
        <div v-else></div>
        <div style="display: flex; gap: 10px;">
          <button class="ad-btn" @click="closeArticleModal">取消</button>
          <button class="ad-btn solid" :disabled="articleModalSaving" @click="saveArticle">
            {{ articleModalSaving ? (editingArticle ? '保存中...' : '生成中...') : (editingArticle ? '保存修改' : '生成文章') }}
          </button>
        </div>
      </div>
    </div>
  </div>

  <!-- ===================== 质量报告 · 闸门判定 + 生成留痕 ===================== -->
  <div v-if="showReportModal" class="ad-pop-wrap" @click.self="closeReport">
    <div class="ad-pop" style="width: 680px; max-width: 94vw;">
      <div class="ad-pop-head">
        <h3 class="ad-h3">质检报告<span class="ad-h3-en">QUALITY REPORT</span></h3>
        <button class="ad-x" @click="closeReport">×</button>
      </div>

      <div v-if="reportLoading" class="ad-empty">加载中...</div>

      <div v-else-if="reportArticle" style="max-height: 62vh; overflow-y: auto; padding-right: 4px;">
        <div style="font-size: 13px; margin-bottom: 14px; line-height: 1.6;">
          <span class="strong">{{ reportArticle.title }}</span>
          <span class="dim"> · ID {{ reportArticle.id }}</span>
        </div>

        <div style="display: flex; gap: 10px; align-items: center; margin-bottom: 16px;">
          <span :class="['ad-chip', statusMeta(reportArticle.status).cls]" style="font-size: 12px; padding: 4px 12px;">
            {{ statusMeta(reportArticle.status).label }}
          </span>
          <span v-if="reportArticle.qualityScore != null" :class="['ad-chip', scoreMeta(reportArticle.qualityScore).cls]" style="font-size: 12px; padding: 4px 12px;">
            质量分 {{ reportArticle.qualityScore }}
          </span>
          <span class="dim" style="font-size: 12px;">
            {{ report.published ? '对用户可见' : '不在公开列表中' }}
          </span>
        </div>

        <template v-if="report.generationRun">
          <div class="ad-label" style="margin-top: 4px;">阻断发布的问题（{{ (report.generationRun.blockersJsonArr || []).length }}）</div>
          <ul v-if="(report.generationRun.blockersJsonArr || []).length" class="rp-list rp-bad">
            <li v-for="(b, i) in report.generationRun.blockersJsonArr" :key="i">{{ b }}</li>
          </ul>
          <div v-else class="dim" style="font-size: 12px; margin-bottom: 12px;">无——这篇没有被任何硬规则拦下。</div>

          <div class="ad-label">记录在案的提醒（{{ (report.generationRun.warningsJsonArr || []).length }}）</div>
          <ul v-if="(report.generationRun.warningsJsonArr || []).length" class="rp-list rp-warn">
            <li v-for="(w, i) in report.generationRun.warningsJsonArr" :key="i">{{ w }}</li>
          </ul>
          <div v-else class="dim" style="font-size: 12px; margin-bottom: 12px;">无</div>

          <div class="ad-label">生成留痕</div>
          <table class="rp-kv">
            <tbody>
              <tr><td>来源</td><td>{{ sourceLabel(report.generationRun.source) }}</td></tr>
              <tr><td>提示词/流水线版本</td><td>{{ report.generationRun.promptVersion || '-' }}</td></tr>
              <tr><td>本地模型</td><td>{{ report.generationRun.modelLocal || '-' }}<span class="dim" v-if="report.generationRun.tokensLocal != null">（{{ report.generationRun.tokensLocal }} tokens）</span></td></tr>
              <tr><td>云端模型</td><td>{{ report.generationRun.modelCloud || '-' }}<span class="dim" v-if="report.generationRun.tokensCloud != null">（{{ report.generationRun.tokensCloud }} tokens）</span></td></tr>
              <tr><td>生成时间</td><td>{{ report.generationRun.createdAt || '-' }}</td></tr>
            </tbody>
          </table>

          <div v-if="report.generationRun.checksObj && Object.keys(report.generationRun.checksObj).length" class="ad-label" style="margin-top: 14px;">分档检查</div>
          <table v-if="report.generationRun.checksObj && Object.keys(report.generationRun.checksObj).length" class="rp-kv">
            <tbody>
              <tr v-for="(v, k) in report.generationRun.checksObj" :key="k">
                <td>{{ k }}</td>
                <td>{{ fmtCheck(v) }}</td>
              </tr>
            </tbody>
          </table>
        </template>

        <div v-else class="ad-err" style="margin-top: 8px;">
          {{ report.note || '该文章没有生成记录' }}
        </div>
      </div>

      <div class="ad-pop-foot">
        <div></div>
        <button class="ad-btn" @click="closeReport">关闭</button>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, ref, reactive, onMounted, onBeforeUnmount } from 'vue'
import ArticleMedicalReview from '@/components/admin/ArticleMedicalReview.vue'
import ArticleClaimReview from '@/components/admin/ArticleClaimReview.vue'
import ArticleCandidateChart from '@/components/admin/ArticleCandidateChart.vue'
import { api } from '@/api'
import { useGenerationTask, type PendingGeneration } from '@/composables/useGenerationTask'
import { fetchFoodCatalog, type CatalogFood } from '@/api/demoFood'
import {
  articleScoreMeta,
  articleStatusMeta,
  formatCheckValue,
  generationSourceLabel,
  parseJsonArray,
  parseJsonObject
} from '@/utils/articleQuality'
import { explainAudienceError, formatAudienceError } from '@/utils/articleAudienceError'

// ============== 文章管理 ==============
const articles = ref<any[]>([])
const articleLoading = ref(false)
const showArticleModal = ref(false)
const articleModalSaving = ref(false)
const articleModalError = ref('')
const editingArticle = ref<any>(null)
const candidateArticle = ref<any>(null)
const candidateRows = ref<any[]>([])
const candidatePayload = ref<any>(null)
const candidateBusy = ref(false)
const candidateError = ref('')
// 未收尾的生成任务（带 generationId）。重试保存必须用它，否则后端会重新调模型。
const generationTask = useGenerationTask()
const pendingGeneration = ref<PendingGeneration | null>(null)
// 长任务状态：超时后前端只知道"没收到响应"，必须能查真实状态/取消，不能当失败
const generationStatusText = ref('')
const generationStatusBusy = ref(false)
let generationPollTimer: ReturnType<typeof setTimeout> | null = null
const GENERATION_POLL_MS = 5000
let generationPollVersion = 0
// AI 推荐（只给候选，不自动选中）
const suggestBusy = ref(false)
const suggestItems = ref<any[]>([])
const suggestUnmatched = ref<string[]>([])
const suggestHint = ref('')
const suggestError = ref('')
const suggestNotes = ref<string[]>([])
const suggestAmbiguous = ref<any[]>([])
// 每个推荐项里用户选中的变体：itemIndex → foodId
const pickedVariant = ref<Record<number, number>>({})
const candidateNotes = reactive<Record<number, string>>({})
const candidateNotice = ref('')
// 审核留痕：AI 预审与具名专业审核必须分开展示，不能合并成一个"通过"。
// AI 预审只是材料，不能替代人工签字，也不能触发发布。
const reviewLedgers = ref<Record<number, any[]>>({})
// 发布历史（T5）：只追加的事件流
const publishHistory = ref<any[]>([])
const rollbackTarget = ref<any>(null)
const rollbackReason = ref('')
// 撤回（下线）：入口在文章行，原因必填；成功后文章状态是终态 withdrawn
const withdrawArticle = ref<any>(null)
const withdrawReason = ref('')
const withdrawBusy = ref(false)
const withdrawError = ref('')
const candidateFoodQuery = ref('')
const candidateFoodResults = ref<CatalogFood[]>([])
const candidateSelectedFoods = ref<CatalogFood[]>([])
const candidateFoodBusy = ref(false)
const candidateFoodError = ref('')
const candidateFoodTotal = ref(0)
const candidateFoodSearched = ref(false)
let candidateFoodSequence = 0
function closeCandidates() {
  if (candidateBusy.value) return
  stopGenerationPolling()
  generationStatusText.value = ''
  candidateArticle.value = null
  pendingGeneration.value = null
  candidateFoodSequence++
}
async function searchCandidateFoods() {
  if (candidateBusy.value) return
  const sequence = ++candidateFoodSequence
  candidateFoodBusy.value = true
  candidateFoodError.value = ''
  candidateFoodResults.value = []
  candidateFoodSearched.value = false
  try {
    const data = await fetchFoodCatalog<{ items: CatalogFood[]; total: number }>(new URLSearchParams({ keyword: candidateFoodQuery.value.trim(), page: '0', size: '24' }))
    if (sequence !== candidateFoodSequence) return
    candidateFoodResults.value = data.items
    candidateFoodTotal.value = data.total
    candidateFoodSearched.value = true
  } catch (e: any) { if (sequence === candidateFoodSequence) candidateFoodError.value = e?.message || '食物查询失败' }
  finally { if (sequence === candidateFoodSequence) candidateFoodBusy.value = false }
}
function isFoodSelected(foodId: number): boolean {
  return candidateSelectedFoods.value.some(food => food.foodId === foodId)
}

/**
 * 让 AI 推荐几样食物。
 *
 * 结果**不自动选中** —— 推荐只是缩小搜索范围，进图表必须人点一下。
 * 这是刻意的：图表带具体数值，谁都不该被"系统已经替你选好了"推着走。
 */
async function suggestFoods() {
  if (suggestBusy.value || candidateBusy.value || !candidateArticle.value) return
  suggestBusy.value = true
  suggestError.value = ''
  try {
    const topic = candidateArticle.value.topic || candidateArticle.value.title || ''
    const data = await api.food.chartSuggest(topic, candidateArticle.value.audience || '', 8)
    suggestItems.value = Array.isArray(data?.items) ? data.items : []
    suggestUnmatched.value = Array.isArray(data?.unmatched) ? data.unmatched : []
    suggestNotes.value = Array.isArray(data?.notes) ? data.notes : []
    suggestAmbiguous.value = Array.isArray(data?.ambiguous) ? data.ambiguous : []
    pickedVariant.value = {}
    const execution = data?.execution || {}
    // 降级要说出来：规则推荐和模型推荐可信度不同，混在一起会让人以为都是 AI 挑的
    suggestHint.value = execution.degraded ? '基础规则推荐（模型暂不可用）' : ''
    if (!suggestItems.value.length) suggestError.value = '没推荐出可用的食物，请手动搜索'
  } catch (e: any) {
    suggestItems.value = []
    suggestUnmatched.value = []
    suggestNotes.value = []
    pickedVariant.value = {}
    suggestHint.value = ''
    suggestError.value = e?.response?.data?.message || e?.message || '推荐失败，请手动搜索'
  } finally {
    suggestBusy.value = false
  }
}

/** 变体的一行摘要：优先膳食纤维，其次热量（只展示，不做取舍） */
function variantSummary(variant: any): string {
  if (!variant || !variant.nutrients) return ''
  const n = variant.nutrients
  const pick = n['膳食纤维'] || n['热量']
  if (!pick) return ''
  return `${pick.value}${pick.unit}`
}

/**
 * 把某条变体加入对比。
 *
 * **必须传具体变体** —— 传 item 是不够的：一个 item 可能对应多条记录，
 * 由系统挑一条就等于替用户决定了生熟口径。
 */
function addVariant(item: any, variant: any) {
  if (!variant || !variant.foodId) return
  if (isFoodSelected(variant.foodId) || candidateSelectedFoods.value.length >= 12) return
  candidateSelectedFoods.value.push({
    foodId: variant.foodId,
    foodName: variant.foodName,
    foodCategory: item?.foodCategory || '',
  })
}

function addPickedVariant(item: any, index: number) {
  const foodId = pickedVariant.value[index]
  const variant = (item?.variants || []).find((v: any) => v.foodId === foodId)
  if (!variant) return
  addVariant(item, variant)
}

function currentFoodIds(): number[] {
  return candidateSelectedFoods.value.map(food => food.foodId)
}

function syncPending() {
  pendingGeneration.value = candidateArticle.value ? generationTask.get(candidateArticle.value.id) : null
}

/** 旧任务还能不能用：食物选择必须和发起时一致，否则后端会判 409（输入变了）。 */
const canRetrySave = computed(() =>
  !!pendingGeneration.value && !!candidateArticle.value &&
  generationTask.sameFoods(pendingGeneration.value.foodIds, currentFoodIds()))

function shortId(id: string) { return id.length > 8 ? id.slice(0, 8) : id }

/**
 * 长任务状态文案。
 *
 * 这些状态来自 AI 侧任务存储，不是前端猜测。超时后前端**不能**把
 * "没收到响应"当成"没执行"——任务可能仍在跑，重来会重复付费。
 */
function generationStatusLabel(view: { status?: string; localCompleted?: boolean } | null | undefined): string {
  if (view?.localCompleted) return '候选稿已保存，可使用同一任务取回。'
  switch (view?.status) {
    case 'queued': return 'AI 排队中…'
    case 'running': return 'AI 仍在生成…'
    case 'cancel_requested': return '取消已受理，等待任务停止…'
    case 'succeeded': return 'AI 已完成，正在保存结果…'
    case 'cancelled': return '任务已取消，结果不会写回。'
    case 'interrupted': return '任务中断（AI 服务重启），需要重新发起。'
    case 'failed': return 'AI 侧生成失败。'
    default: return '无法确认任务状态，稍后再查。'
  }
}

function stopGenerationPolling() {
  generationPollVersion++
  if (generationPollTimer) {
    clearTimeout(generationPollTimer)
    generationPollTimer = null
  }
}

/**
 * 轮询 AI 侧真实状态。
 *
 * 只读、不触发生成；只在任务未收尾时持续。终态由用户决定动作：
 * succeeded → 提示重试保存取回；cancelled/failed → 停止轮询。
 */
function scheduleGenerationPoll(articleId: number, generationId: string) {
  stopGenerationPolling()
  const version = generationPollVersion
  generationPollTimer = setTimeout(async () => {
    generationPollTimer = null
    if (!candidateArticle.value || candidateArticle.value.id !== articleId) return
    try {
      const view = await api.article.generationStatus(articleId, generationId)
      if (version !== generationPollVersion) return
      const status = String(view?.status || '')
      generationStatusText.value = generationStatusLabel(view)
      if (!view?.localCompleted && ['queued', 'running', 'cancel_requested'].includes(status)) {
        scheduleGenerationPoll(articleId, generationId)
      }
    } catch {
      if (version !== generationPollVersion) return
      // 状态未知：不猜，下一轮再查
      generationStatusText.value = '暂时无法确认状态（AI 不可达），稍后再查。'
      scheduleGenerationPoll(articleId, generationId)
    }
  }, GENERATION_POLL_MS)
}

async function refreshGenerationStatus() {
  if (!candidateArticle.value || !pendingGeneration.value || generationStatusBusy.value) return
  const articleId = candidateArticle.value.id
  const generationId = pendingGeneration.value.generationId
  generationStatusBusy.value = true
  try {
    const view = await api.article.generationStatus(articleId, generationId)
    generationStatusText.value = generationStatusLabel(view)
  } catch (e: any) {
    generationStatusText.value = e?.response?.data?.message || '暂时无法确认状态（AI 不可达）'
  } finally { generationStatusBusy.value = false }
}

/** 取消长任务。已终态时后端幂等返回：取消成功才清任务，避免把已完成的结果丢掉。 */
async function cancelGeneration() {
  if (!candidateArticle.value || !pendingGeneration.value || generationStatusBusy.value) return
  const articleId = candidateArticle.value.id
  const generationId = pendingGeneration.value.generationId
  generationStatusBusy.value = true
  candidateError.value = ''
  try {
    const view = await api.article.cancelGeneration(articleId, generationId)
    const status = String(view?.status || '')
    generationStatusText.value = generationStatusLabel(view)
    if (status === 'cancelled') {
      generationTask.clear(articleId)
      pendingGeneration.value = null
      stopGenerationPolling()
      candidateNotice.value = '已取消本次生成，结果不会写回。'
    } else if (status === 'succeeded') {
      stopGenerationPolling()
      candidateNotice.value = '取消未生效：AI 已完成。请用「重试保存」取回结果（不会重新生成）。'
    }
  } catch (e: any) {
    candidateError.value = e?.response?.data?.message || e?.message || '取消失败，请稍后重试'
  } finally { generationStatusBusy.value = false }
}

async function runGeneration(task: PendingGeneration) {
  if (candidateBusy.value || !candidateArticle.value) return
  candidateBusy.value = true
  candidateError.value = ''
  candidateNotice.value = '正在生成单篇候选，请保留此窗口。'
  const articleId = candidateArticle.value.id
  generationStatusText.value = ''
  // 长任务可能超过 axios 超时；轮询只读状态，不会触发新的生成
  scheduleGenerationPoll(articleId, task.generationId)
  try {
    const row = await api.article.generateCandidate(articleId, task.foodIds, task.generationId)
    // 成功才清任务：失败要留着 ID，否则下次"重试"会变成"新生成"
    stopGenerationPolling()
    generationStatusText.value = ''
    generationTask.clear(articleId)
    pendingGeneration.value = null
    candidateRows.value = [row, ...candidateRows.value]
    candidateNotice.value = '候选稿已保存，请检查证据与正文；当前公开文章保留。'
  } catch (e: any) {
    candidateNotice.value = ''
    const data = e?.response?.data || {}
    const message = data.message || e?.message || '生成失败'
    const code = data.errorCode
    const responseLost = e?.code === 'ERR_NETWORK' && !e?.response
    const audienceHint = explainAudienceError(code, message)
    if (audienceHint.kind !== 'unknown') {
      stopGenerationPolling()
      generationTask.clear(articleId)
      pendingGeneration.value = null
      generationStatusText.value = ''
      candidateError.value = `${audienceHint.title}：${message}。请先核对原文的题目和目标人群，再发起候选生成。`
    } else if (code === 'CANDIDATE_SAVE_FAILED') {
      // 产物已保留 → 记住任务，提示"重试保存不会重新调模型"
      stopGenerationPolling()
      if (data.generationId && data.generationId !== task.generationId) {
        generationTask.adopt(articleId, data.generationId, task.foodIds)
      }
      pendingGeneration.value = generationTask.get(articleId)
      candidateError.value = `${message}。可直接点「使用同一任务重试」，系统会复用已保存的产物。`
    } else if (['GENERATION_CONFLICT', 'ARTICLE_CHANGED', 'ARTIFACT_MISSING', 'GENERATION_NOT_FOUND'].includes(code)) {
      // 这些状态下旧产物已经不能复用，留着 ID 只会让用户反复撞同一个错误
      stopGenerationPolling()
      generationTask.clear(articleId)
      pendingGeneration.value = null
      candidateError.value = message
    } else if (code === 'GENERATION_CANCELLED') {
      stopGenerationPolling()
      generationTask.clear(articleId)
      pendingGeneration.value = null
      candidateNotice.value = '已取消本次生成，结果不会写回。'
    } else if (code === 'GENERATION_FAILED' || code === 'GENERATION_INTERRUPTED'
      || code === 'AI_QUEUE_TIMEOUT' || code === 'AI_SERVICE_UNAVAILABLE') {
      // 明确失败：任务不会再有结果，停止轮询，保留 ID 供用户决定是否重试
      stopGenerationPolling()
      candidateError.value = message
    } else if (code === 'GENERATION_TIMEOUT' || code === 'GENERATION_IN_PROGRESS'
      || code === 'GENERATION_STATUS_UNKNOWN' || e?.code === 'ECONNABORTED' || responseLost) {
      // **结果未知**：不能当失败。任务可能仍在 AI 侧执行，继续轮询并可取消。
      generationStatusText.value = '服务端可能仍在处理或已保存结果，可查询任务状态。'
      if (!generationPollTimer) scheduleGenerationPoll(articleId, task.generationId)
      candidateError.value = responseLost ? '未收到服务端响应，请先查询状态。' : message
    } else {
      stopGenerationPolling()
      candidateError.value = message
    }
  } finally { candidateBusy.value = false }
}

/** 新任务：生成新 ID。用户主动"再来一次"走这里，代价是重新调模型。 */
async function generateCandidate() {
  if (candidateBusy.value || !candidateArticle.value) return
  const task = generationTask.begin(candidateArticle.value.id, currentFoodIds())
  pendingGeneration.value = task
  await runGeneration(task)
}

/** 同一 ID 和食物输入可复用后端已保存的产物。 */
async function retrySave() {
  if (candidateBusy.value || !pendingGeneration.value || !canRetrySave.value) return
  await runGeneration(pendingGeneration.value)
}
async function reviewCandidate(row: any, accept: boolean) {
  if (candidateBusy.value || !candidateArticle.value || (accept && row.technicalStatus !== 'passed')) return
  candidateBusy.value = true
  candidateError.value = ''
  try {
    const updated = await api.article.reviewCandidate(candidateArticle.value.id, row.id,
      { version: row.version, accept, note: candidateNotes[row.id] || '' })
    candidateRows.value = candidateRows.value.map(item => item.id === row.id ? updated : item)
    void loadReviewLedger(updated)
  } catch (e: any) { candidateError.value = e?.response?.data?.message || e?.message || '审核失败，请刷新后重试' }
  finally { candidateBusy.value = false }
}
/**
 * 候选状态文案。
 *
 * 优先用 S2.1 拆出来的 reviewStatus / publishStatus；旧候选没有这两个字段，
 * 旧 status 仅用于历史展示，不能作为发布权限依据。
 *
 * publishStatus 的 withdrawn / superseded 是**正常终态**（下线 / 被新版本取代），
 * 不是数据异常，必须有各自文案，否则正常收尾的候选会被误读成故障。
 */
function candidateStateLabel(row: any): string {
  if (row.publishStatus === 'published') return '已发布上线'
  if (row.publishStatus === 'withdrawn') return '已撤回下线'
  if (row.publishStatus === 'superseded') return '已被新版本取代'
  if (row.publishStatus != null && row.publishStatus !== 'draft') return '状态异常'
  if (row.reviewStatus != null) {
    switch (row.reviewStatus) {
      case 'approved': return row.technicalStatus === 'passed' ? '已审核，待发布' : '已审核，技术检查待完成'
      case 'rejected': return '未通过'
      case 'stale': return '审核已失效'
      case 'pending': return '待人工审核'
      default: return '状态异常'
    }
  }
  if (row.status === 'reviewed') return '历史审核记录，需复核'
  if (row.status === 'rejected') return '未通过'
  return '待人工审核'
}
function canPublishCandidate(row: any): boolean {
  return row.technicalStatus === 'passed'
    && row.reviewStatus === 'approved'
    && row.publishStatus === 'draft'
}
function technicalStateLabel(row: any): string {
  switch (row.technicalStatus) {
    case 'passed': return '通过'
    case 'failed': return '未通过（存在阻断问题）'
    case 'error': return '未完成（报告缺失或异常）'
    case 'not_run': return '尚未运行'
    default: return '状态未知'
  }
}
function ledgerOf(row: any, kind: string, decision?: string): any | undefined {
  const rows = reviewLedgers.value[row.id] || []
  return rows.find(item => item.kind === kind && (decision == null || item.decision === decision))
}
function aiPrecheckSummary(row: any): string {
  const record = ledgerOf(row, 'ai_precheck')
  if (!record) return '未提交（不构成审核）'
  return `${record.reviewer || '未知提交人'} · ${formatPubTime(record.reviewedAt)} · 仅供人工参考，不构成审核`
}
function humanApprovalSummary(row: any): string {
  if (row.reviewStatus === 'stale') return '已失效（内容在审核后变化）'
  if (row.reviewStatus === 'rejected') return '已退回'
  if (row.reviewStatus !== 'approved') return '待人工审核'
  const record = ledgerOf(row, 'human_review', 'approved')
  if (!record) return '标为通过但缺少审核留痕（不可发布）'
  return `${record.reviewer || '未知审核人'} · ${formatPubTime(record.reviewedAt)}`
    + ` · 受审版本 ${shortHash(record.payloadHash || row.reviewedPayloadHash)}`
}
function shortHash(value?: string | null): string {
  return value ? value.slice(0, 12) : '缺失'
}
/**
 * 从候选报告里取 Python 已产出的逐条论断复核包。
 *
 * 这是 review_packet（机器清单），不是专业审核结论；读取失败就返回 null，
 * 页面显示"尚无论断检查记录"，绝不当成零问题。
 */
function claimPacket(row: any): any | null {
  const report = parseJsonObject(row?.reportJson)
  const binding = report?.generationContext?.claim_binding
  const packet = binding?.review_packet
  return packet && Array.isArray(packet.items) && packet.items.length ? packet : null
}
const CLAIM_CODE_LABELS: Record<string, string> = {
  claim_population_scope_not_retained: '被引来源是专病人群，句子和段落都没保留人群',
  claim_population_mismatch: '论断人群在来源里没有出现',
  claim_citation_missing: '需要证据的句子没有引用',
  claim_sentence_support_insufficient: '整句对齐不足，需人工复核',
  claim_sentence_support_undetermined: '机器无法判定，需人工复核',
  claim_source_page_span_not_unique: '跨页表把枚举项劈开，单页锚点不够',
  chart_range_closes_open_bound: '开放上界被画成闭区间',
  chart_title_row_mismatch: '图表标题与数据行对象不一致',
  claim_specialist_condition_missing: '专项做法缺少适用前提',
  claim_abstract_scope_overreach: '摘要把证据缺口写成范围外结论',
  claim_numbers_only_no_sentence_support: '只有数字对齐，整句没有被支持'
}
function claimCodeLabel(code: unknown): string {
  const key = String(code || '')
  return CLAIM_CODE_LABELS[key] || key || '未命名检查项'
}
function claimDecisionLabel(decision: unknown): string {
  if (decision === 'accepted') return '已接受'
  if (decision === 'rejected') return '已退回'
  return '待审'
}
function ledgerKindLabel(kind: string): string {
  if (kind === 'ai_precheck') return 'AI 预审（材料）'
  if (kind === 'human_review') return '人工审核'
  return kind || '未知类型'
}
async function loadReviewLedger(row: any) {
  if (!candidateArticle.value) return
  try {
    reviewLedgers.value = {
      ...reviewLedgers.value,
      [row.id]: await api.article.candidateReviewLedger(candidateArticle.value.id, row.id),
    }
  } catch {
    // 留痕读取失败不阻断候选浏览；页面会显示"未提交/待人工审核"，
    // 发布闸门仍在服务端，不能靠前端状态放行。
  }
}
async function loadReviewLedgers(rows: any[]) {
  await Promise.all(rows.map(row => loadReviewLedger(row)))
}
/**
 * 发布上线：审核通过之后的独立一步。
 * 后端会再校验一次技术检查与专业审核，前端这里只是不让人白点。
 */
async function publishCandidate(row: any) {
  if (candidateBusy.value || !candidateArticle.value || !canPublishCandidate(row)) return
  candidateBusy.value = true
  candidateError.value = ''
  candidateNotice.value = ''
  try {
    await api.article.publishCandidate(candidateArticle.value.id, row.id)
    candidateRows.value = candidateRows.value.map(item =>
      item.id === row.id ? { ...item, publishStatus: 'published' } : item)
    candidateNotice.value = '已发布上线'
    loadArticles()
    await loadPublishHistory()
  } catch (e: any) { candidateError.value = e?.response?.data?.message || e?.message || '发布失败，请刷新后重试' }
  finally { candidateBusy.value = false }
}

async function loadPublishHistory() {
  if (!candidateArticle.value) return
  try {
    const list = await api.article.publications(candidateArticle.value.id)
    publishHistory.value = Array.isArray(list) ? list : []
  } catch {
    publishHistory.value = []
  }
}

function formatPubTime(ms: number | null | undefined) {
  if (!ms) return '时间未知'
  const d = new Date(ms)
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`
}

/** 发布历史事件类型 → 人话。撤回不是发布，不能混在同一个词里。 */
function pubEventLabel(eventType: string | null | undefined): string {
  if (eventType === 'ROLLBACK') return '回滚'
  if (eventType === 'WITHDRAW') return '撤回下线'
  return '发布'
}

/** 回滚是破坏性操作，先要原因再确认，不做"一点就回滚" */
function askRollback(p: any) {
  rollbackTarget.value = p
  rollbackReason.value = ''
}

function cancelRollback() {
  rollbackTarget.value = null
  rollbackReason.value = ''
}

async function confirmRollback(p: any) {
  if (candidateBusy.value || !candidateArticle.value || !rollbackReason.value.trim()) return
  candidateBusy.value = true
  candidateError.value = ''
  candidateNotice.value = ''
  try {
    const articleId = candidateArticle.value.id
    await api.article.rollbackPublication(articleId, p.id, {
      expectedArticleRevision: candidateArticle.value.contentRevision,
      reason: rollbackReason.value.trim(),
      idempotencyKey: `rb-${p.id}-${Date.now()}`
    })
    candidateNotice.value = '已回滚到该次发布之前'
    cancelRollback()
    await loadPublishHistory()
    loadArticles()
  } catch (e: any) {
    candidateError.value = e?.response?.data?.message || e?.message || '回滚失败，请刷新后重试'
  } finally { candidateBusy.value = false }
}

/**
 * 撤回（下线）：破坏性且不可自愈，先要原因再确认。
 * 成功后立即重拉列表 —— 状态徽标、撤回入口的可见性都以服务端状态为准。
 */
function askWithdraw(article: any) {
  if (withdrawBusy.value) return
  withdrawArticle.value = article
  withdrawReason.value = ''
  withdrawError.value = ''
}

function cancelWithdraw() {
  if (withdrawBusy.value) return
  withdrawArticle.value = null
  withdrawReason.value = ''
  withdrawError.value = ''
}

async function confirmWithdraw() {
  const article = withdrawArticle.value
  const reason = withdrawReason.value.trim()
  if (!article || !reason || withdrawBusy.value) return
  withdrawBusy.value = true
  withdrawError.value = ''
  try {
    const updated: any = await api.article.withdrawPublication(article.id, {
      // 带上当前版本做 CAS：期间别人改过文章就拒绝，不覆盖别人的修改
      expectedArticleRevision: article.contentRevision,
      reason,
      idempotencyKey: `wd-${article.id}-${Date.now()}`
    })
    withdrawArticle.value = null
    withdrawReason.value = ''
    alert('已撤回，公开阅读端已下线')
    await loadArticles()
    // 候选面板正开着同一篇：候选状态与发布历史都变了，一并刷新。
    // 撤回本身已成功，刷新失败不能回显成"撤回失败"。
    if (candidateArticle.value && candidateArticle.value.id === article.id) {
      candidateArticle.value = {
        ...candidateArticle.value,
        status: updated?.status || 'withdrawn',
        contentRevision: updated?.contentRevision ?? candidateArticle.value.contentRevision
      }
      try {
        const rows = await api.article.candidates(article.id)
        candidateRows.value = Array.isArray(rows) ? rows : []
      } catch {
        // 候选列表刷新失败不影响撤回结果，下次打开面板会重新拉取
      }
      await loadPublishHistory()
    }
  } catch (e: any) {
    withdrawError.value = e?.response?.data?.message || e?.message || '撤回失败，请刷新后重试'
  } finally {
    withdrawBusy.value = false
  }
}

async function openCandidates(article: any) {
  if (candidateBusy.value) return
  candidateArticle.value = article
  syncPending()
  candidateRows.value = []
  candidatePayload.value = null
  candidateError.value = ''
  candidateNotice.value = ''
  publishHistory.value = []
  cancelRollback()
  candidateFoodSequence++
  candidateFoodQuery.value = ''
  candidateFoodResults.value = []
  candidateSelectedFoods.value = []
  suggestItems.value = []
  suggestUnmatched.value = []
  suggestHint.value = ''
  suggestError.value = ''
  suggestNotes.value = []
  suggestAmbiguous.value = []
  pickedVariant.value = {}
  candidateFoodBusy.value = false
  candidateFoodError.value = ''
  candidateFoodSearched.value = false
  candidateBusy.value = true
  try {
    candidateRows.value = await api.article.candidates(article.id)
    // 审核留痕与发布历史并行拉取；留痕读取失败不阻断候选浏览
    await Promise.all([loadReviewLedgers(candidateRows.value), loadPublishHistory()])
  } catch (e: any) { candidateError.value = e?.message || '读取候选稿失败' }
  finally { candidateBusy.value = false }
}
async function readCandidate(event: Event) {
  candidatePayload.value = null
  candidateError.value = ''
  const file = (event.target as HTMLInputElement).files?.[0]
  if (!file) return
  try {
    if (file.size > 2 * 1024 * 1024) throw new Error('文件超过 2 MB')
    const data = JSON.parse(await file.text())
    const response = data.article || data.response || data.data?.response
    if (typeof response !== 'string' || !response.trim()) throw new Error('文件缺少母稿正文')
    candidatePayload.value = { response, validation: data.validation || data.data?.validation,
      pipeline_version: data.pipeline_version || data.data?.pipeline_version,
      food_dataset: data.evidence?.food_dataset || data.food_dataset || data.data?.food_dataset }
  } catch (e: any) { candidateError.value = e?.message || '文件解析失败' }
}
async function saveCandidate() {
  if (!candidateArticle.value || !candidatePayload.value || candidateBusy.value) return
  candidateBusy.value = true
  candidateError.value = ''
  const id = candidateArticle.value.id
  try {
    const row = await api.article.stageCandidate(id, candidatePayload.value)
    candidateRows.value = [row, ...candidateRows.value]
    candidatePayload.value = null
  } catch (e: any) { candidateError.value = e?.message || '保存失败' }
  finally { candidateBusy.value = false }
}

// ============== 质量报告 ==============
const showReportModal = ref(false)
const reportLoading = ref(false)
const reportArticle = ref<any>(null)
const report = ref<any>({})

/** 发布闸门三态与分数分档口径：与后端 ArticlePublishGate 对齐，见 utils/articleQuality */
const statusMeta = articleStatusMeta
const scoreMeta = articleScoreMeta
const sourceLabel = generationSourceLabel
const fmtCheck = formatCheckValue

const openReport = async (article: any) => {
  showReportModal.value = true
  reportLoading.value = true
  reportArticle.value = article
  report.value = {}
  try {
    const data: any = await api.article.qualityReport(article.id)
    const d = data && typeof data === 'object' && 'data' in data && data.data ? data.data : data
    // blockers/warnings/checks 在库里是 JSON 字符串，解析成数组/对象供模板直接渲染
    const run = d?.generationRun
    if (run) {
      run.blockersJsonArr = parseJsonArray(run.blockersJson)
      run.warningsJsonArr = parseJsonArray(run.warningsJson)
      run.checksObj = parseJsonObject(run.checksJson)
    }
    report.value = d || {}
  } catch (e: any) {
    console.warn('加载质量报告失败', e)
    report.value = { note: e?.response?.data?.message || e?.message || '加载失败' }
  } finally {
    reportLoading.value = false
  }
}

const closeReport = () => {
  showReportModal.value = false
  reportArticle.value = null
  report.value = {}
}

const articleForm = reactive<any>({
  title: '',
  topic: '',
  content: '',
  summary: '',
  tags: '',
  category: '',
  audience: ''
})

const loadArticles = async () => {
  articleLoading.value = true
  try {
    // 管理端要看到全部：/api/articles 默认只返回已发布，
    // 被闸门拦下的 pending_review / rejected 也必须出现在这里，否则无从处理
    const data = await api.article.list({ includeUnpublished: true })
    articles.value = Array.isArray(data) ? data : []
  } catch (e) {
    console.warn('加载文章列表失败', e)
    articles.value = []
  } finally {
    articleLoading.value = false
  }
}

const closeArticleModal = () => {
  showArticleModal.value = false
  articleModalSaving.value = false
  articleModalError.value = ''
  editingArticle.value = null
  articleForm.title = ''
  articleForm.topic = ''
  articleForm.content = ''
  articleForm.summary = ''
  articleForm.tags = ''
  articleForm.category = ''
  articleForm.audience = ''
}

const editArticle = (article: any) => {
  editingArticle.value = article
  articleForm.title = article.title || ''
  articleForm.topic = article.topic || ''
  articleForm.content = article.content || ''
  articleForm.summary = article.summary || ''
  articleForm.tags = article.tags || ''
  articleForm.category = article.category || ''
  articleForm.audience = article.audience || ''
  showArticleModal.value = true
}

const deleteArticle = async (article: any) => {
  if (!confirm(`确认删除文章「${article.title}」？此操作不可恢复。`)) return
  try {
    await api.article.delete(article.id)
    alert('已删除')
    loadArticles()
  } catch (e: any) {
    alert(e?.response?.data?.message || e?.message || '删除失败')
  }
}

const saveArticle = async () => {
  articleModalSaving.value = true
  articleModalError.value = ''
  try {
    if (editingArticle.value) {
      if (!articleForm.title.trim()) {
        articleModalError.value = '请输入文章标题'
        return
      }
      await api.article.update(editingArticle.value.id, {
        title: articleForm.title.trim(),
        topic: articleForm.topic.trim(),
        content: articleForm.content.trim(),
        summary: articleForm.summary.trim(),
        tags: articleForm.tags.trim(),
        category: articleForm.category.trim(),
        audience: articleForm.audience.trim()
      })
      alert('保存成功')
    } else {
      // 生成新文章：只填主题 + 目标人群，标题/分类/摘要/内容/标签由 AI 自动生成
      if (!articleForm.topic.trim()) {
        articleModalError.value = '请输入文章主题'
        return
      }
      const res: any = await api.article.generate(
        articleForm.topic.trim(),
        articleForm.audience.trim()
      )
      const data = Array.isArray(res?.articles) ? res : (res?.data || res || {})
      const list: any[] = Array.isArray(data?.articles) ? data.articles : []
      const score = data?.qualityScore
      const blockers: any[] = Array.isArray(data?.blockers) ? data.blockers : []
      // technicalStatus 是 S2.1 拆出来的四态。「检查没跑成」和「稿子有问题」要分开说：
      // 前者重试就行，后者才需要营养师改内容。旧文案一律说"进入人工复核"，
      // 等于让人拿着一个跑失败的检查去审稿。
      const techError = data?.technicalStatus === 'error'
      const gateNote =
        data?.status === 'rejected'
          ? `，已被闸门阻断发布（${blockers.length} 项）`
          : techError
            ? '，自动检查未完成（报告缺失或格式异常），建议重试生成'
            : data?.status === 'pending_review'
              ? '，已进入人工复核，暂不对外可见'
              : ''
      alert(
        `生成完成：共 ${list.length} 篇` +
        (score != null ? `，质量分 ${score}` : '') +
        (data?.passed === false ? '，存在质量问题需人工复核' : '') +
        gateNote
      )
    }
    closeArticleModal()
    loadArticles()
  } catch (e: any) {
    // 人群门禁的三种结果要给出不同动作：冲突→改人群或改题目；需要澄清→明确人群；
    // 未声明→先选人群。只显示后端原文的话，用户知道"为什么失败"却不知道"下一步改什么"。
    const data = e?.response?.data
    const hint = explainAudienceError(data?.errorCode, data?.message || e?.message)
    articleModalError.value = formatAudienceError(hint)
  } finally {
    articleModalSaving.value = false
  }
}

// ============== 初始化 ==============
onMounted(() => {
  loadArticles()
})
// 离开页面必须停掉轮询，否则定时器会在组件销毁后继续打接口
onBeforeUnmount(stopGenerationPolling)
</script>

<style scoped>
.candidate-text { white-space: pre-wrap; overflow-wrap: anywhere; max-height: 340px; overflow: auto; font: inherit; line-height: 1.8; }
.candidate-compare { display: grid; grid-template-columns: 1fr 1fr; gap: 20px; }
.candidate-foods { margin: 16px 0; padding: 14px; border: 1px solid #dce4df; border-radius: 12px; }
.candidate-audit { margin: 12px 0; padding: 12px 14px; border: 1px solid #dce4df; border-radius: 12px; }
.candidate-audit p { margin: 4px 0; }
.candidate-food-search, .candidate-food-results { display: flex; flex-wrap: wrap; gap: 8px; margin: 10px 0; }
.candidate-food-search input { flex: 1; min-width: 180px; }
.claim-packet { margin: 12px 0; padding: 12px 14px; border: 1px solid #e7d9b8; border-radius: 12px; background: #fffdf7; }
.claim-packet-table { width: 100%; border-collapse: collapse; font-size: 12px; line-height: 1.7; }
.claim-packet-table th, .claim-packet-table td { border-bottom: 1px solid #eee5d2; padding: 6px 8px; text-align: left; vertical-align: top; }
.claim-packet-text { max-width: 320px; overflow-wrap: anywhere; }
@media (max-width: 700px) { .candidate-compare { grid-template-columns: 1fr; } }
/* 质量报告弹窗内的清单与键值表（复用 admin-theme 的配色变量） */
.rp-list {
  margin: 0 0 14px;
  padding: 10px 14px 10px 32px;
  border-radius: 10px;
  font-size: 12.5px;
  line-height: 1.8;
  list-style: disc;
}
.rp-list.rp-bad {
  border: 1px dashed var(--ad-red);
  color: var(--ad-red);
  background: rgba(220, 80, 70, 0.06);
}
.rp-list.rp-warn {
  border: 1px dashed var(--ad-warn);
  color: var(--ad-warn);
  background: rgba(230, 160, 60, 0.06);
}
.rp-kv {
  width: 100%;
  border-collapse: collapse;
  font-size: 12.5px;
  margin-bottom: 6px;
}
.rp-kv td {
  padding: 7px 10px;
  border-bottom: 1px solid var(--ad-line);
  vertical-align: top;
  line-height: 1.6;
}
.rp-kv td:first-child {
  width: 150px;
  color: var(--ad-sub);
  white-space: nowrap;
}

/* 未收尾生成任务的提示（docs/142）
   用中性黄不用红：这不是错误，是"有一份已经花过钱的产物可以复用"。 */
.candidate-retry {
  margin: 10px 0;
  padding: 10px 12px;
  border-left: 3px solid #c9a227;
  background: rgba(201, 162, 39, 0.08);
  border-radius: 4px;
}
.candidate-retry p { margin: 0 0 8px; font-size: 13px; line-height: 1.6; }
.candidate-retry-warn { color: #8a6d1f; }

/* AI 推荐区（docs/143） */
.candidate-ai { margin: 10px 0; padding: 10px 12px; border-radius: 10px;
  background: rgba(120, 140, 130, 0.06); border: 1px dashed #cfd9d4; }
.candidate-ai-hint { margin-left: 8px; font-size: 12px; color: #8a6d1f; }
.candidate-ai-near { margin-left: 4px; font-size: 10px; padding: 0 4px; border-radius: 3px;
  background: rgba(201, 162, 39, 0.18); color: #8a6d1f; }
.candidate-ai-miss { margin: 6px 0 0; font-size: 12px; color: #6b6b6b; }

/* 推荐列表（docs/144：变体必须人选） */
.candidate-ai-list { display: flex; flex-direction: column; gap: 8px; margin: 10px 0; }
.candidate-ai-item { padding: 8px 10px; background: #fff; border: 1px solid #e2e8e4; border-radius: 8px; }
.candidate-ai-title { display: flex; align-items: center; gap: 6px; margin-bottom: 6px; }
.candidate-ai-need { font-size: 11px; padding: 1px 6px; border-radius: 3px;
  background: rgba(201, 162, 39, 0.16); color: #8a6d1f; }
.candidate-ai-warn { font-size: 11px; padding: 1px 6px; border-radius: 3px;
  background: rgba(200, 80, 60, 0.12); color: #a33; }
.candidate-ai-variant { display: flex; align-items: center; gap: 6px; padding: 4px 2px;
  font-size: 13px; cursor: pointer; }
.candidate-ai-variant .v-cond { font-size: 11px; padding: 1px 5px; border-radius: 3px;
  background: rgba(80, 110, 100, 0.12); color: #456; }
.candidate-ai-variant .v-num { font-size: 12px; color: #667; margin-left: auto; }
.candidate-ai-variant .v-picked { font-size: 11px; color: #2a7; }
.candidate-ai-reason { margin: 6px 0 0; font-size: 12px; color: #556; }
.candidate-ai-reason.removed { color: #a33; }
.candidate-ai-notes { margin: 8px 0 0; padding-left: 18px; font-size: 12px; color: #8a6d1f; }
.candidate-ai-notes li { margin: 2px 0; }
.candidate-ai-ambig { margin: 6px 0; font-size: 12px; color: #8a6d1f; }
.candidate-ai-ambig p { margin: 2px 0; }
</style>
