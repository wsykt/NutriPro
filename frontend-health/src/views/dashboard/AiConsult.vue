<template>
  <div class="cs-page">
    <!-- ===== 顾问台星轨头像带 ===== -->
    <div class="cs-band">
      <StarCrumbs hub-label="知识中心" hub-group="knowledge"
                  :hub-icon="BookOpen" leaf-label="AI 咨询" :leaf-icon="MessageCircle"
                  margin-right="6px"
                      hide-on-mobile />
      <div class="cs-avatar">
        <span class="orb"></span>
        <span class="core"><Sparkles :size="15" /></span>
      </div>
      <div class="tt">
        <b>星语顾问</b>
        <span><i></i>在线 · 已读取你的健康档案</span>
      </div>
      <span class="model">ASTRAL · 诊档引擎</span>
    </div>

    <div class="cs-body">
      <!-- ===== 对话区 ===== -->
      <div class="cs-chat">
        <div ref="msgsRef" class="cs-msgs">
          <div v-if="welcomeBadge" class="welcome-badge">
            <Sparkles :size="12" />
            <span>正在分析{{ welcomeBadge === 'weekly' ? '本周' : '本月' }}健康数据（来自健康星报）</span>
          </div>

          <!-- 空态欢迎 -->
          <div v-if="messages.length === 0 && !loading" class="msg">
            <span class="mavatar"><Sparkles :size="12" /></span>
            <div class="bub">
              你好，星语顾问已就位。我可以基于你的<b>个人档案、今日指标与饮食记录</b>做饮食健康分析——点击右侧「星问」快速提问，或直接输入你的问题。
            </div>
          </div>

          <div
            v-for="(m, idx) in messages"
            :key="idx"
            class="msg"
            :class="{ user: m.role === 'user', 'agent-card': !!m.agent }"
          >
            <span class="mavatar"><component :is="m.role === 'user' ? User : Sparkles" :size="12" /></span>
            <!-- 打字星点 -->
            <div v-if="isTyping(m, idx)" class="bub bub-typing">
              <span class="tdots"><i></i><i></i><i></i></span>
            </div>
            <div v-else class="bub">
              <div v-if="m.role === 'ai' && m.recordId" class="rec-chip">记录 ID #{{ m.recordId }}</div>
              <!-- 仪轨结果卡 -->
              <div v-if="m.agent" class="agent-frame">
                <div class="ar-h"><component :is="agentIcon(m.agent)" :size="13" />{{ agentTitle(m.agent) }}</div>
                <div class="ar-b markdown-body" v-html="renderMd(stripAgentHeader(m.content))"></div>
              </div>
              <template v-else>
                <div v-if="m.role === 'user'" class="whitespace-pre-wrap">{{ m.content }}</div>
                <div v-else class="markdown-body" v-html="renderMd(m.content)"></div>
              </template>
              <!-- 任务卡（P3-P1）：多轮任务的进度与日程，可随对话持续修改 -->
              <div v-if="m.role === 'ai' && m.taskCard" class="task-card">
                <div class="tc-h">
                  <ListChecks :size="13" />
                  <span class="tc-title">{{ m.taskCard.title }}</span>
                  <span class="tc-status" :class="m.taskCard.status">{{ taskStatusLabel(m.taskCard.status) }}</span>
                </div>
                <div class="tc-progress">
                  <div class="tc-bar"><i :style="{ width: taskProgress(m.taskCard) + '%' }"></i></div>
                  <span class="tc-num">{{ taskDone(m.taskCard) }}/{{ (m.taskCard.items || []).length }} 天已排</span>
                </div>
                <ul v-if="(m.taskCard.items || []).length" class="tc-items">
                  <li v-for="it in m.taskCard.items" :key="it.key">
                    <b>{{ it.key }}</b>
                    <span :class="{ empty: !it.content }">{{ it.content || '待安排' }}</span>
                  </li>
                </ul>
                <div class="tc-foot">v{{ m.taskCard.version }} · 直接说「周二换蒸鱼」即可修改</div>
              </div>
              <!-- 周报任务卡（A3）：真实独立 run，状态全部来自服务端 -->
              <div v-if="m.role === 'ai' && (m.weeklyRun || m.weeklyRunError)" class="wkr-card">
                <div class="wkr-h">
                  <Calendar :size="13" />
                  <span class="wkr-title">个人周报</span>
                  <span v-if="m.weeklyRun" class="wkr-state" :class="weeklyStatusVisual(m.weeklyRun.view?.status).tone">
                    {{ weeklyStatusVisual(m.weeklyRun.view?.status).label }}
                  </span>
                </div>
                <template v-if="m.weeklyRun">
                  <div class="wkr-id">run_id {{ m.weeklyRun.runId }}</div>
                  <div class="wkr-line">统计区间：{{ periodText(m.weeklyRun.view?.period) }}</div>
                  <div class="wkr-line">覆盖天数：{{ coverageText(m.weeklyRun.view?.result?.coverage) }}</div>
                  <div v-if="dataQualityVisual(m.weeklyRun.view?.result?.data_quality)" class="wkr-line">
                    数据质量：{{ dataQualityVisual(m.weeklyRun.view?.result?.data_quality)?.label }}
                  </div>
                  <div v-if="missingSources(m.weeklyRun.view).length" class="wkr-line wkr-bad">
                    缺项：{{ missingSources(m.weeklyRun.view).map(s => weeklyStepLabel(s.step_id)).join('、') }}
                  </div>
                  <div class="wkr-actions">
                    <button type="button" class="wkr-btn" :disabled="weeklyBusy"
                            @click="openWeekly(m.weeklyRun.runId, m.weeklyRun.relationId)">
                      查看知衡任务
                    </button>
                    <button v-if="canRecover(m.weeklyRun.view)" type="button" class="wkr-btn"
                            :disabled="weeklyBusy" @click="continueWeekly(m)">
                      继续处理
                    </button>
                  </div>
                </template>
                <div v-else class="wkr-err">{{ m.weeklyRunError }}</div>
              </div>
              <!-- 写回提议卡（F-6）：AI 识别到"帮我记一下…"，确认后才落库 -->
              <div
                v-if="m.role === 'ai' && m.writeProposal"
                class="wp-card"
                :class="isWriteBlocked(m.writeProposal) ? 'blocked' : m.writeProposal.state"
              >
                <div class="wp-h">
                  <ClipboardCheck :size="13" />
                  <span class="wp-title">帮你记一笔</span>
                  <span class="wp-state" :class="wpState(m.writeProposal).cls">{{ wpState(m.writeProposal).text }}</span>
                </div>
                <div class="wp-body">{{ wpSummary(m.writeProposal) }}</div>
                <!-- 影响范围：确认前必须可见（写什么、写到哪、能不能改） -->
                <div v-if="wpShowImpact(m.writeProposal)" class="wp-impact">{{ m.writeProposal.impact }}</div>
                <!-- 一条消息多个食物：逐条显示份量、匹配情况与候选（docs/194） -->
                <div v-if="wpShowItems(m.writeProposal)" class="wp-items">
                  <div v-for="(it, i) in m.writeProposal.items" :key="i" class="wp-item">
                    <div class="wp-item-line">
                      <span class="wp-item-idx">{{ i + 1 }}</span>
                      <span class="wp-item-name">{{ wpItemName(it, i, m.writeProposal) }}</span>
                      <span
                        v-if="wpItemWeight(it, i, m.writeProposal) != null"
                        class="wp-item-w"
                        :class="{ estimated: it.weight_source === 'estimated' && m.writeProposal.state === 'pending' }"
                      >{{ wpItemAmountLabel(it, i, m.writeProposal) }}</span>
                      <span class="wp-item-match" :class="it.match">{{ it.match_label }}</span>
                    </div>
                    <!-- 估算依据：说清按什么折算，不只丢一个克数 -->
                    <div v-if="wpItemBasis(it, m.writeProposal)" class="wp-item-basis">{{ wpItemBasis(it, m.writeProposal) }}</div>
                    <!-- 自然份量多规格：面包按 50g/包，1片=50g 或 25g 由用户选 -->
                    <div
                      v-if="m.writeProposal.state === 'pending' && it.needs_portion_confirm && it.portion_options && it.portion_options.length"
                      class="wp-variants wp-portions"
                    >
                      <span class="wp-variants-hint">份量口径（{{ it.amount_text }}）：</span>
                      <button
                        v-for="opt in it.portion_options"
                        :key="opt.grams"
                        class="wp-cand"
                        :class="{ selected: it.eat_weight === opt.grams }"
                        :disabled="writingBack"
                        @click="selectItemPortion(m.writeProposal, it, opt)"
                      >{{ opt.label }}</button>
                    </div>
                    <!-- 确认前可直接改重量：改后的值就是保存值与营养快照依据 -->
                    <div
                      v-if="m.writeProposal.state === 'pending' && (wpItemWeight(it, i, m.writeProposal) != null || it.needs_portion_confirm)"
                      class="wp-item-edit"
                    >
                      <label>重量</label>
                      <input
                        type="number" min="1" max="5000" step="1"
                        :value="wpItemWeight(it, i, m.writeProposal)"
                        :disabled="writingBack"
                        @change="setItemWeight(m.writeProposal, it, $event)"
                      />
                      <span>g</span>
                      <span class="wp-item-src" :class="it.weight_source">{{ wpItemSourceHint(it) }}</span>
                    </div>
                    <!-- 生熟/品种：需要时可改选，不选按通用条目记录，不替用户猜 -->
                    <div
                      v-if="m.writeProposal.state === 'pending' && it.variants && it.variants.length"
                      class="wp-variants"
                    >
                      <span class="wp-variants-hint">生熟/品种（可选）：</span>
                      <button
                        v-for="v in it.variants"
                        :key="v.food_id"
                        class="wp-cand"
                        :class="{ selected: it.food_id === v.food_id }"
                        :disabled="writingBack"
                        @click="selectItemVariant(m.writeProposal, it, v)"
                      >{{ v.food_name }}</button>
                    </div>
                    <div
                      v-if="m.writeProposal.state === 'pending' && it.candidates && it.candidates.length"
                      class="wp-candidates"
                    >
                      <div class="wp-cand-hint">这一条匹配到 {{ it.candidates.length }} 个候选，请先选择：</div>
                      <button
                        v-for="c in it.candidates"
                        :key="c.food_id"
                        class="wp-cand"
                        :class="{ selected: it.food_id === c.food_id }"
                        :disabled="writingBack"
                        @click="selectItemCandidate(m.writeProposal, it, c)"
                      >
                        {{ c.food_name }}<span v-if="c.calorie != null" class="wp-cand-cal">{{ c.calorie }} kcal/100g</span>
                      </button>
                    </div>
                  </div>
                </div>
                <!-- 食物解析不唯一：必须由用户选，绝不默认猜一个食物（旧单条形态） -->
                <div
                  v-else-if="m.writeProposal.state === 'pending' && m.writeProposal.candidates && m.writeProposal.candidates.length"
                  class="wp-candidates"
                >
                  <div class="wp-cand-hint">
                    <template v-if="m.writeProposal.params?.food_id">已选定食物，也可改选其他候选：</template>
                    <template v-else>匹配到 {{ m.writeProposal.candidates.length }} 个候选食物，请先选择要记录的具体食物：</template>
                  </div>
                  <button
                    v-for="c in m.writeProposal.candidates"
                    :key="c.food_id"
                    class="wp-cand"
                    :class="{ selected: m.writeProposal.params?.food_id === c.food_id }"
                    :disabled="writingBack"
                    @click="selectWriteCandidate(m.writeProposal, c)"
                  >
                    {{ c.food_name }}<span v-if="c.calorie != null" class="wp-cand-cal">{{ c.calorie }} kcal/100g</span>
                  </button>
                </div>
                <div v-if="m.writeProposal.state === 'failed'" class="wp-error">
                  {{ m.writeProposal.error || '记录失败，请稍后重试' }}
                </div>
                <!-- 有一条解析不到：整批不提交，逐条点名卡在哪 -->
                <div
                  v-if="m.writeProposal.state === 'pending' && m.writeProposal.blocked && m.writeProposal.blocked.length"
                  class="wp-error"
                >
                  <div v-for="b in m.writeProposal.blocked" :key="b.item">{{ b.message }}</div>
                </div>
                <!-- 记录之后：实算营养 + 改/删（docs/209），不刷新也能看到这次结果 -->
                <template v-if="m.writeProposal.state === 'done'">
                  <div v-if="m.writeProposal.deleted" class="wp-deleted">
                    已删除这一餐，今日营养汇总已同步更新。
                  </div>
                  <template v-else>
                    <div v-if="m.writeProposal.result" class="wp-result">
                      <div class="wp-result-h">营养结果（服务端实算）</div>
                      <div class="wp-result-grid">
                        <span>热量 <b>{{ fmtNutrient(m.writeProposal.result.nutrition?.totals?.calorie) }}</b> kcal</span>
                        <span>蛋白 <b>{{ fmtNutrient(m.writeProposal.result.nutrition?.totals?.protein) }}</b> g</span>
                        <span>脂肪 <b>{{ fmtNutrient(m.writeProposal.result.nutrition?.totals?.fat) }}</b> g</span>
                        <span>碳水 <b>{{ fmtNutrient(m.writeProposal.result.nutrition?.totals?.carb) }}</b> g</span>
                      </div>
                      <div class="wp-result-meta">
                        <span class="ok">{{ foodCoverageText(m.writeProposal.result.nutrition) }}</span>
                        <span :class="missingNutrientLabels(m.writeProposal.result.nutrition).length ? 'warn' : 'ok'">
                          {{ nutrientCoverageText(m.writeProposal.result.nutrition) }}
                        </span>
                        <span v-if="calcVersionText(m.writeProposal.result.nutrition)" class="ver">
                          {{ calcVersionText(m.writeProposal.result.nutrition) }}
                        </span>
                      </div>
                    </div>
                    <div v-else class="wp-note">
                      已记录。营养结果暂时取不到；只读取服务端实算结果，不用估算值补齐。
                    </div>
                    <p v-if="m.writeProposal.result" class="wp-note">这是这一餐的已知营养合计，不代表全天摄入，也不据此判断全天不足或超标。</p>
                    <div v-if="m.writeProposal.resultError" class="wp-note" role="status">{{ m.writeProposal.resultError }}</div>
                    <button v-if="m.writeProposal.mealId" class="wp-mini" :disabled="m.writeProposal.resultLoading || m.writeProposal.saving || m.writeProposal.deleting" @click="reloadMealSnapshot(m.writeProposal)">
                      {{ m.writeProposal.resultLoading ? '读取营养中…' : (m.writeProposal.result ? '刷新营养结果' : '重试读取营养（不会重复记录）') }}
                    </button>
                    <div v-if="m.writeProposal.dietRunId || m.writeProposal.dietRunError || m.writeProposal.dietAttachError" class="wp-note wp-diet">
                      <template v-if="m.writeProposal.dietRunId">
                        <button type="button" class="underline" @click="openDietRunId = m.writeProposal?.dietRunId || ''">
                          查看知衡任务
                        </button>
                      </template>
                      <template v-else>饮食协调任务未创建：{{ m.writeProposal.dietRunError }}（不影响你确认写库）</template>
                      <template v-if="m.writeProposal.dietAttachError"><br />{{ m.writeProposal.dietAttachError }}</template>
                    </div>

                    <!-- 修改：改份量 / 换食物，保存后营养随之更新 -->
                    <div v-if="m.writeProposal.editing" class="wp-edit">
                      <div v-for="(row, ri) in m.writeProposal.editItems" :key="ri" class="wp-edit-row">
                        <div class="wp-edit-food">
                          <span>{{ row.foodName || '未选食物' }}</span>
                          <button class="wp-mini" :disabled="m.writeProposal.saving" @click="row.searching = !row.searching">
                            换食物
                          </button>
                        </div>
                        <div class="wp-edit-weight">
                          <input v-model.number="row.eatWeight" type="number" min="1" max="5000" />
                          <span>g</span>
                        </div>
                        <button
                          class="wp-mini danger"
                          :disabled="m.writeProposal.saving"
                          @click="removeEditItem(m.writeProposal, ri)"
                        >
                          移除
                        </button>
                        <div v-if="row.searching" class="wp-edit-search">
                          <input v-model="row.keyword" placeholder="搜索食物，如：米饭" @keyup.enter="searchEditFood(row)" />
                          <button class="wp-mini" :disabled="m.writeProposal.saving" @click="searchEditFood(row)">搜索</button>
                          <div v-if="row.searching && row.results.length" class="wp-edit-results">
                            <button v-for="f in row.results" :key="f.foodId" @click="pickEditFood(row, f)">
                              {{ f.foodName }}
                            </button>
                          </div>
                        </div>
                      </div>
                      <div v-if="m.writeProposal.editError" class="wp-edit-err">{{ m.writeProposal.editError }}</div>
                      <div class="wp-actions">
                        <button class="wp-btn primary" :disabled="m.writeProposal.saving" @click="saveMealEdit(m.writeProposal)">
                          {{ m.writeProposal.saving ? '保存中…' : '保存修改' }}
                        </button>
                        <button class="wp-btn" :disabled="m.writeProposal.saving" @click="cancelMealEdit(m.writeProposal)">
                          取消
                        </button>
                      </div>
                    </div>
                    <div v-else class="wp-actions">
                      <button
                        class="wp-btn"
                        :disabled="m.writeProposal.deleting || !m.writeProposal.result"
                        @click="openMealEditor(m.writeProposal)"
                      >
                        改份量 / 改食物
                      </button>
                      <button
                        class="wp-btn danger"
                        :disabled="m.writeProposal.deleting || (!m.writeProposal.result && !m.writeProposal.mealId)"
                        @click="requestDeleteMeal(m.writeProposal)"
                      >
                        {{ m.writeProposal.deleting ? '删除中…' : (m.writeProposal.confirmDelete ? '再点一次确认删除' : '删除这一餐') }}
                      </button>
                    </div>
                    <div v-if="!m.writeProposal.editing && m.writeProposal.editError" class="wp-edit-err">
                      {{ m.writeProposal.editError }}
                    </div>
                  </template>
                </template>
                <div v-if="m.writeProposal.state === 'pending' || m.writeProposal.state === 'failed'" class="wp-actions">
                  <button
                    v-if="!isWriteBlocked(m.writeProposal) && !m.writeProposal.conflict"
                    class="wp-btn primary"
                    :disabled="writingBack || !canConfirmWrite(m.writeProposal)"
                    @click="confirmWriteProposal(m.writeProposal)"
                  >
                    {{ writingBack ? '记录中…' : (m.writeProposal.state === 'failed' ? '重试' : '确认记录') }}
                  </button>
                  <button class="wp-btn" :disabled="writingBack" @click="dismissWriteProposal(m.writeProposal)">
                    {{ isWriteBlocked(m.writeProposal) ? '知道了' : '忽略' }}
                  </button>
                </div>
              </div>
              <!-- 反馈条：仅对有 traceId 的 AI 回答、且非错误消息显示 -->
              <div
                v-if="m.role === 'ai' && m.traceId && !m.content.startsWith('[错误]') && !loading"
                class="fb-bar"
              >
                <template v-if="!m.feedback">
                  <button class="fb-btn" title="这条回答有帮助" @click="sendFeedback(idx, 'up')">
                    <ThumbsUp :size="12" />
                  </button>
                  <button
                    class="fb-btn"
                    :class="{ active: m.showReasons }"
                    title="这条回答有问题"
                    @click="sendFeedback(idx, 'down')"
                  >
                    <ThumbsDown :size="12" />
                  </button>
                  <span v-if="m.showReasons" class="fb-reasons">
                    <button
                      v-for="r in FEEDBACK_REASONS"
                      :key="r.value"
                      class="fb-reason"
                      @click="sendFeedback(idx, 'down', r.value)"
                    >{{ r.label }}</button>
                  </span>
                </template>
                <span v-else class="fb-done">已收到反馈 · 谢谢</span>
              </div>
            </div>
          </div>
        </div>

        <!-- ===== P3-P2 主动提醒横幅：系统基于数据主动说话，可 知道了 / 撤回 ===== -->
        <div v-if="proactiveEnabled && proactiveBanners.length" class="pa-strip">
          <div
            v-for="n in proactiveBanners"
            :key="n.notification_id"
            class="pa-banner"
            :class="n.severity"
          >
            <BellRing :size="14" class="pa-ico" />
            <div class="pa-body">
              <div class="pa-title">{{ n.title }}</div>
              <div class="pa-text">{{ n.content }}</div>
            </div>
            <div class="pa-actions">
              <button type="button" class="pa-btn" @click="dismissNotification(n)">知道了</button>
              <button
                type="button"
                class="pa-btn ghost"
                title="这条提醒不适合我，撤回后不再展示"
                @click="recallNotification(n)"
              >撤回</button>
            </div>
          </div>
        </div>
        <!-- opt-in 提示条：主动触达必须用户先同意（三件套之一） -->
        <div
          v-else-if="proactiveEnabled && proactiveOptInRequired && !proactiveOptIn"
          class="pa-strip"
        >
          <div class="pa-banner optin">
            <Bell :size="14" class="pa-ico" />
            <div class="pa-body">
              <div class="pa-text">开启「主动提醒」后，我会结合你的饮食与运动数据主动给出健康提示（可随时关闭）。</div>
            </div>
            <div class="pa-actions">
              <button type="button" class="pa-btn" :disabled="proactiveBusy" @click="enableProactive">开启</button>
            </div>
          </div>
        </div>
        <!-- 主动提醒操作反馈：开启/忽略失败必须让用户知道（原来 catch 全静默，
             用户点了没任何反应，也不会重试；dismiss 还是乐观移除，失败后
             服务端会再推，用户以为已忽略） -->
        <div v-if="proactiveHint" class="pa-strip pa-hint" :class="{ err: proactiveHintErr }">
          <div class="pa-banner">
            <div class="pa-body"><div class="pa-text">{{ proactiveHint }}</div></div>
            <div class="pa-actions">
              <button type="button" class="pa-btn" @click="proactiveHint = ''">知道了</button>
            </div>
          </div>
        </div>

        <div v-if="imageData || multimodalHint" class="cs-multimodal">
          <div v-if="imageData" class="cs-img-preview">
            <img :src="imageData" alt="待发送的图片" />
            <button type="button" class="img-x" title="移除图片" @click="imageData = null">×</button>
          </div>
          <span v-if="multimodalHint" class="mm-hint">{{ multimodalHint }}</span>
        </div>
        <form class="cs-input" @submit.prevent="handleSend">
          <button
            type="button"
            class="tool-btn"
            title="上传食物照片 / 体检单（发送时自动识别内容）"
            :disabled="loading || imageBusy"
            @click="fileInput?.click()"
          >
            <Loader2 v-if="imageBusy" :size="15" class="spin" />
            <Paperclip v-else :size="15" />
          </button>
          <button
            type="button"
            class="tool-btn"
            :class="{ on: micOn }"
            title="语音提问（浏览器识别 → 本地模型理解意图）"
            :disabled="loading"
            @click="toggleVoice"
          >
            <Mic :size="15" />
          </button>
          <input ref="fileInput" type="file" accept="image/*" class="hidden-file" @change="onPickImage" />
          <div class="fld">
            <PenLine :size="14" />
            <input
              ref="inputEl"
              v-model="input"
              placeholder="向星语顾问提问…（例：我今天吃了炸鸡，要注意什么？）"
              required
              :disabled="loading"
            />
          </div>
          <button type="submit" class="cs-send" :disabled="loading">
            <Send :size="14" />{{ loading ? '星算中…' : '发送' }}
          </button>
        </form>
      </div>

      <!-- ===== 右栏星轨 ===== -->
      <aside class="cs-rail">
        <div class="rail-h"><Orbit :size="11" />星问 · 快捷提问</div>
        <button
          v-for="(q, idx) in quickQuestions"
          :key="idx"
          class="qstar"
          :disabled="loading"
          @click="ask(q)"
        >
          <span class="qn">✦</span>{{ q }}
        </button>

        <div class="rail-h mt"><Orbit :size="11" />AI 仪轨</div>
        <div class="ag-grid">
          <button
            v-for="a in agents"
            :key="a.key"
            class="ag"
            :disabled="!!agentLoading"
            @click="runAgent(a.key)"
          >
            <component :is="a.icon" :size="15" />
            <span class="ag-lb">{{ a.label }}</span>
            <Loader2 v-if="agentLoading === a.key" class="ag-spin" :size="12" />
          </button>
        </div>

        <!-- 周报任务：截止日可选，留空用服务端默认（上一个完整周） -->
        <div class="wk-date">
          <label for="wk-end">周报截止日</label>
          <input id="wk-end" v-model="weeklyEndDate" type="date" :disabled="weeklyBusy" />
          <span>留空 = 服务端默认上一个完整周</span>
        </div>

        <!-- ===== P2 长期记忆（D4：可见即可控）===== -->
        <div class="rail-h mt"><Brain :size="11" />AI 记住的我</div>
        <div class="mem-panel">
          <div class="mem-hint">
            待确认候选点「记住」后才成为长期记忆；确认记忆只影响后续建议，不等于已记餐。
          </div>
          <!-- 待确认：抽到候选先摆出来，用户点「记住」才写入记忆 -->
          <div v-if="pendingItems.length || pendingLoading" class="mem-pending">
            <div class="mem-pending-h">待确认 <span>{{ pendingItems.length }}</span></div>
            <div v-if="pendingLoading && !pendingItems.length" class="mem-empty">加载中…</div>
            <div v-for="c in pendingItems" :key="c.id" class="mem-row pending">
              <template v-if="pendingEditId === c.id">
                <input
                  v-model="pendingEditText"
                  class="mem-input"
                  maxlength="40"
                  @keyup.enter="saveEditPending(c)"
                />
                <button class="mem-mini primary" :disabled="pendingBusy === c.id" @click="saveEditPending(c)">保存</button>
                <button class="mem-mini" @click="pendingEditId = ''">取消</button>
              </template>
              <template v-else>
                <span class="mem-tag" :class="'k-' + c.kind">{{ memKindLabel(c.kind) }}</span>
                <span class="mem-txt">
                  {{ c.content }}
                  <i v-if="c.origin_run_id" class="mem-origin" :title="c.origin_run_id">
                    来自{{ memorySourceLabel(c.source) }} · 任务 {{ shortId(c.origin_run_id) }}
                    <template v-if="c.origin_turn_seq"> · 第 {{ c.origin_turn_seq }} 轮</template>
                  </i>
                  <i v-else-if="c.origin_turn_seq" class="mem-origin">来自 #{{ c.origin_turn_seq }}</i>
                  <i v-if="c.source_text" class="mem-basis" :title="c.source_text">
                    依据：{{ c.source_text }}
                  </i>
                </span>
                <button class="mem-mini primary" :disabled="pendingBusy === c.id" @click="confirmPending(c)">记住</button>
                <button class="mem-mini" :disabled="pendingBusy === c.id" @click="startEditPending(c)">编辑</button>
                <button class="mem-mini" :disabled="pendingBusy === c.id" @click="rejectPending(c)">忽略</button>
              </template>
            </div>
          </div>
          <div v-if="memLoading" class="mem-empty">加载中…</div>
          <template v-else-if="memItems.length">
            <div v-for="m in memItems" :key="m.id" class="mem-row">
              <span class="mem-tag" :class="'k-' + m.kind">{{ memKindLabel(m.kind) }}</span>
              <span class="mem-txt">
                {{ m.content }}
                <i v-if="m.origin_run_id" class="mem-origin" :title="m.origin_run_id">
                  来自{{ memorySourceLabel(m.source) }} · 任务 {{ shortId(m.origin_run_id) }}
                </i>
                <i v-else-if="m.origin_turn_seq" class="mem-origin">来自 #{{ m.origin_turn_seq }}</i>
                <i v-if="m.source_text" class="mem-basis" :title="m.source_text">
                  依据：{{ m.source_text }}
                </i>
              </span>
              <button class="mem-del" title="删除这条记忆" @click="retireMemory(m)">
                <Trash2 :size="12" />
              </button>
            </div>
          </template>
          <div v-else class="mem-empty">还没有记忆 —— 聊天中提到偏好/忌口会自动沉淀</div>

          <div class="mem-add">
            <select v-model="memKind" class="mem-kind">
              <option value="preference">偏好</option>
              <option value="constraint">禁忌</option>
              <option value="habit">习惯</option>
              <option value="goal">目标</option>
            </select>
            <input
              v-model="memDraft"
              class="mem-input"
              placeholder="补充一条，如：不喝奶茶"
              maxlength="40"
              @keyup.enter="addMemory"
            />
            <button class="mem-btn" :disabled="!memDraft.trim() || memBusy" @click="addMemory">
              <Plus :size="12" />
            </button>
          </div>
        </div>

        <!-- ===== 07 §5 多分支：对话回溯 ===== -->
        <div class="rail-h mt"><History :size="11" />对话回溯</div>
        <div class="trace-panel">
          <div v-if="!currentConversationId" class="mem-empty">开始对话后，这里会列出每条回答的编号，可随时引用</div>
          <div v-else-if="historyLoading" class="mem-empty">加载中…</div>
          <template v-else-if="historyTurns.length">
            <div v-for="t in historyTurns" :key="t.seq" class="trace-row" @click="quoteTurn(t.seq)">
              <span class="trace-seq">#{{ t.seq }}</span>
              <span v-if="t.capability" class="trace-cap">{{ capLabel(t.capability) }}</span>
              <!-- 历史回答的执行方式：降级与"状态未知"都要标出来，
                   不能让人以为每条历史都是模型正常生成的 -->
              <span v-if="t.execution_status === 'degraded'" class="trace-flag degraded">基础规则</span>
              <span v-else-if="t.execution_status === 'unknown'" class="trace-flag unknown">状态未知</span>
              <span class="trace-text">{{ snippet(t.content) }}</span>
              <span class="trace-quote">引用</span>
            </div>
          </template>
          <div v-else class="mem-empty">暂无历史回答</div>
        </div>

        <div class="rail-h mt"><Gauge :size="11" />今日星盘快照</div>
        <div class="snap">
          <template v-if="lastSnapshot">
            <div class="srow"><Calendar :size="12" />日期<b>{{ lastSnapshot.date }}</b></div>
            <div class="srow"><User :size="12" />档案<b>{{ lastSnapshot.profile?.username }} · {{ lastSnapshot.profile?.gender }} · {{ lastSnapshot.profile?.age }}岁</b></div>
            <div class="srow"><Ruler :size="12" />体征<b>{{ lastSnapshot.profile?.height_cm }} cm · {{ lastSnapshot.profile?.weight_kg }} kg</b></div>
            <div class="srow"><Scale :size="12" />BMI<b>{{ lastSnapshot.profile?.bmi }}</b></div>
            <div class="sdiv"></div>
            <div class="srow">
              <UtensilsCrossed :size="12" />今日饮食
              <b v-if="lastSnapshot.today_diet_total?.total_food_items > 0">
                {{ lastSnapshot.today_diet_total.total_food_items }} 种食材<template v-if="lastSnapshot.today_diet_total.total_meals > 0"> · {{ lastSnapshot.today_diet_total.total_meals }} 餐</template>
              </b>
              <b v-else>暂无记录</b>
            </div>
            <div v-if="lastSnapshot.today_diet_total?.total_calories_kcal != null" class="srow">
              <Calculator :size="12" />今日热量<b>{{ lastSnapshot.today_diet_total.total_calories_kcal }} kcal</b>
            </div>
            <template v-if="lastSnapshot.today_diet && lastSnapshot.today_diet.length > 0">
              <div class="sdiv"></div>
              <div v-for="(meal, idx) in lastSnapshot.today_diet" :key="'m' + idx" class="meal">
                <div class="meal-h"><b>{{ meal.meal_type }}</b><span>{{ meal.food_items_count }} 项 · {{ meal.meal_calories_kcal }} kcal</span></div>
                <p>
                  <span v-for="(f, fi) in meal.foods" :key="fi">{{ f.food_name }}{{ Number(fi) < (meal.foods as any[]).length - 1 ? '、' : '' }}</span>
                </p>
              </div>
            </template>
          </template>
          <div v-else class="snap-empty">提问后将显示你的健康数据快照</div>
        </div>

        <div class="rail-note">
          AI 建议仅供参考，如涉及用药、严重健康问题，请及时咨询专业医生。每次对话记录会存入数据库，方便日后回顾。
        </div>
      </aside>
    </div>
    <DietRunDrawer v-if="openDietRunId" :run-id="openDietRunId" @close="openDietRunId = ''" />
    <WeeklyRunDrawer v-if="openWeeklyRunId" :run-id="openWeeklyRunId"
                     :relation-id="openWeeklyRelationId"
                     @close="openWeeklyRunId = ''"
                     @updated="syncWeeklyCard"
                     @noted="onWeeklyNoted" />
  </div>
</template>

<script setup lang="ts">
import { ref, onMounted, onScopeDispose, nextTick, watch } from 'vue'
import { useRoute } from 'vue-router'
import { useUserStore } from '@/stores/user'
import { useDietStore } from '@/stores/diet'
import { api } from '@/api'
import {
  isWriteConflict, isMealChanged, MEAL_CHANGED_MESSAGE,
  WRITE_CONFLICT_MESSAGE, mealWriteFailureText, writeFailureText
} from '@/utils/apiError'
import { newClientToken } from '@/utils/identityGuard'
import { extractConfirmedMealId } from '@/utils/dietWrite'
import { NUTRIENT_LABELS } from '@/utils/nutritionStatus'
import { getCache, setCache, removeCache, getIdentityGeneration, onIdentityChange, resolveActAsUserId, getCurrentUserId } from '@/utils/storage'
import { useMealSnapshotRecovery, type MealSnapshot } from '@/composables/useMealSnapshotRecovery'
import { startDietRun, attachDietMeal } from '@/api/personalDiet'
import DietRunDrawer from '@/components/agent-office/DietRunDrawer.vue'
import {
  startWeeklyRun,
  recoverWeeklyRun,
  type WeeklyRunView,
} from '@/api/personalWeekly'
import WeeklyRunDrawer from '@/components/agent-office/WeeklyRunDrawer.vue'
import {
  canRecover,
  coverageText,
  dataQualityVisual,
  missingSources,
  periodText,
  weeklyFailure,
  weeklyStatusVisual,
  weeklyStepLabel,
} from '@/features/agent-office/weeklyRun'
import {
  BarChart3,
  ListChecks,
  TrendingUp,
  Activity,
  Loader2,
  Send,
  PenLine,
  Orbit,
  Gauge,
  Calendar,
  User,
  Ruler,
  Scale,
  UtensilsCrossed,
  Calculator,
  Sparkles,
  BookOpen,
  MessageCircle,
  ThumbsUp,
  ThumbsDown,
  Paperclip,
  Mic,
  Bell,
  BellRing,
  Brain,
  Trash2,
  Plus,
  History,
  ClipboardCheck,
} from 'lucide-vue-next'
import { marked } from 'marked'
import { useSpeechRecognition } from '@/composables/useSpeechRecognition'
import type { Component } from 'vue'
import StarCrumbs from '@/components/StarCrumbs.vue'

marked.setOptions({ breaks: true, gfm: true })

/* 安全消毒：marked v18 默认把输入中的原始 HTML 原样透传，AI 输出（或回放的对话记录）可能被
 * 提示词注入成 <img onerror>/<script> 等，导致存储型 XSS。这里用 DOMParser 构建 DOM 后剔除
 * 危险标签与 on* 事件属性、javascript:/data: 伪协议，再序列化。
 */
function sanitizeHtml(html: string): string {
  if (!html) return ''
  if (typeof DOMParser === 'undefined') return String(html).replace(/</g, '&lt;')
  const doc = new DOMParser().parseFromString(html, 'text/html')
  const dangerous = ['script', 'iframe', 'object', 'embed', 'link', 'base', 'meta', 'form', 'input']
  dangerous.forEach((tag) => doc.querySelectorAll(tag).forEach((el) => el.remove()))
  doc.querySelectorAll('*').forEach((el) => {
    Array.from(el.attributes).forEach((attr) => {
      const name = attr.name.toLowerCase()
      const value = attr.value.trim().toLowerCase()
      if (name.startsWith('on')) {
        el.removeAttribute(attr.name)
      } else if ((name === 'href' || name === 'src' || name === 'xlink:href') &&
                 (value.startsWith('javascript:') || value.startsWith('vbscript:') || value.startsWith('data:text/html'))) {
        el.removeAttribute(attr.name)
      }
    })
  })
  return doc.body.innerHTML
}

function renderMd(text: string): string {
  if (!text) return ''
  // 流式渲染时，如果最后一个字符是换行，marked 会把它吃掉，追加 0 宽空格让视觉连贯
  const t = text + (text.endsWith('\n') ? '\u200b' : '')
  try {
    return sanitizeHtml(String(marked.parse(t)))
  } catch {
    return String(text).replace(/</g, '&lt;')
  }
}

const userStore = useUserStore()
const route = useRoute()
const dietStore = useDietStore()
const input = ref('')
const loading = ref(false)
const welcomeBadge = ref<string | null>(null)
const agentLoading = ref<string | false>(false)
const messages = ref<Array<{
  role: 'user' | 'ai'
  content: string
  recordId?: number
  agent?: string
  /** 个人周报任务卡（A3）：run_id 原样保留，状态全部来自服务端 */
  weeklyRun?: {
    runId: string
    relationId: number | null
    view: WeeklyRunView | null
  }
  /** 周报任务创建/恢复失败的原因（如实展示，不伪装成已创建） */
  weeklyRunError?: string
  /** 本次链路的 traceId（SSE onTrace 回调写入），反馈归因全靠它 */
  traceId?: string
  /** 该回答对应的用户原始问题，反馈时随 answer 一起带回以回流 few-shot 库 */
  question?: string
  /** 已提交的反馈状态；非空表示已反馈过，按钮置灰 */
  feedback?: { rating: 'up' | 'down'; reason?: string; ts: number }
  /** 点👎后是否展开归因选项 */
  showReasons?: boolean
  /** P3-P1 任务卡：多轮任务的状态/进度/日程（done 事件 payload.task_card） */
  taskCard?: any
  /** F-6 写回提议卡：AI 识别到"帮我记一下…"时下发（payload.write_proposal），
   *  用户点确认才真正落库（两段式，AI 不能自己写） */
  writeProposal?: {
    connector: string
    params: Record<string, any>
    summary: string
    /** 影响范围：确认前让用户看清会写什么（WP-05） */
    impact?: string
    /** 食物解析不唯一时的候选；不选不发确认请求（旧单条形态） */
    candidates?: { food_id: number; food_name: string; calorie?: number | null }[]
    /** 一条消息多个食物：逐条明细；每条各自带份量/匹配情况/候选（docs/194） */
    items?: {
      food_name: string
      eat_weight?: number | null
      food_id?: number
      matched_name?: string
      match?: string
      match_label?: string
      candidates?: { food_id: number; food_name: string; calorie?: number | null }[]
      /** 原始数量（"2个"）与折算依据：显示"2个≈100g（估算）" */
      amount_text?: string | null
      unit?: string | null
      /** estimated=按份量折算 / stated=句中有克重 / user=用户改过 */
      weight_source?: 'estimated' | 'stated' | 'user' | 'unspecified' | string | null
      weight_basis?: string | null
      /** 生熟/品种变体：需要时可由用户改选，不选按通用条目记录 */
      variants?: { food_id: number; food_name: string; state?: string | null }[]
      /** 自然份量不能唯一折算：等用户选口径或填克重，未选不可保存 */
      needs_portion_confirm?: boolean
      portion_options?: { grams: number; per_piece_grams?: number; label: string }[]
    }[]
    /** 任一条解析不到时整批不可提交，这里点明是哪一条 */
    blocked?: { item: number; food_name: string; message: string }[]
    state?: 'pending' | 'done' | 'dismissed' | 'failed'
    /** 写回失败原因（与"用户取消"区分：取消是 dismissed，无错误） */
    error?: string
    /** 同 token 内容冲突（docs/198）：本次内容与上次已写入的不同，绝不能当成功 */
    conflict?: boolean
    /** 记录成功后的实算营养快照（docs/209）：热量/蛋白/脂肪/碳水 + 覆盖率 + 计算版本 */
    mealId?: number
    /** 原始发送语句：用于识别"同一句重复发送"，避免重复建任务 */
    message?: string
    /** 真实饮食协调任务 id：知衡 → 食记 → 确认 → Java 保存 → 量衡 */
    dietRunId?: string
    /** 协调任务创建失败的原因（如实展示，不伪装成已完成） */
    dietRunError?: string
    /** 已保存餐次回传给协调任务，量衡据此读取营养快照 */
    dietAttached?: boolean
    /** 回传 meal_id 失败时的原因（餐次本身已保存） */
    dietAttachError?: string
    result?: MealSnapshot
    resultLoading?: boolean
    resultError?: string
    /** 已删除这一餐（撤销）；删除后不再展示营养与编辑入口 */
    deleted?: boolean
    /** 正在编辑份量/食物 */
    editing?: boolean
    saving?: boolean
    deleting?: boolean
    editError?: string
    /** 删除需点两次，避免误触 */
    confirmDelete?: boolean
    /**
     * 修改/删除的幂等令牌（docs/221）：同一次操作重试复用同一个，
     * 服务端据此回放首次结果，不会产生第二次效果。
     */
    editToken?: string
    /** 令牌绑定的内容签名：内容改了就要换新令牌，否则会被判成"内容冲突" */
    editTokenSignature?: string
    deleteToken?: string
    editItems?: Array<{
      foodId: number | null
      foodName: string
      eatWeight: number
      keyword: string
      searching: boolean
      results: Array<{ foodId: number; foodName: string }>
    }>
  }
}>>([])
const lastSnapshot = ref<any>(null)
const msgsRef = ref<HTMLElement | null>(null)

/* ===== 07 §5 多分支：对话回溯（按 #编号 召回历史回答）=====
 * 后端已把每条回答存档并标号（conversation/turn_store）。这里把"AI 给过的回答"
 * 摆到侧栏，用户点「引用」或直接输入「#编号 …」即可让 AI 基于那条历史回答续写/调整。
 */
const historyTurns = ref<any[]>([])
const historyLoading = ref(false)
/** 当前会话 id（来自 done 事件的 conversation_id），用于拉取本会话的回答树 */
const currentConversationId = ref<string | null>(null)
/**
 * 会话 id 的本地续存（按身份隔离，登出时随 scope 缓存一起清掉）。
 * 没有它，刷新后既不知道上一轮属于哪个会话，也不会把 id 带回给后端续写；
 * 聊天记录就只剩服务端存档、页面上却一片空白。
 */
const CONVERSATION_CACHE_KEY = 'ai_consult_conversation_id'
const CONVERSATION_CACHE_TTL_MIN = 180
/** 输入框元素引用（引用历史回答后聚焦） */
const inputEl = ref<HTMLInputElement | null>(null)

/* 消息自动滚到底部（流式增量也跟随） */
watch(messages, () => {
  nextTick(() => {
    const el = msgsRef.value
    if (el) el.scrollTop = el.scrollHeight
  })
}, { deep: true })

/* 打字星点：最后一条 ai 消息尚无实质内容时显示 */
function isTyping(m: { role: string; content: string }, idx: number): boolean {
  return loading.value && m.role === 'ai' &&
    idx === messages.value.length - 1 &&
    (m.content === '' || m.content === '正在思考...')
}

/* ===== AI 仪轨配置 ===== */
const agents: Array<{ key: string; label: string; icon: Component }> = [
  { key: 'nutrition', label: '营养分析', icon: BarChart3 },
  { key: 'dietPlan', label: '膳食计划', icon: ListChecks },
  { key: 'weeklyReport', label: '周报生成', icon: TrendingUp },
  { key: 'weeklyTask', label: '周报任务', icon: Calendar },
  { key: 'exercise', label: '运动建议', icon: Activity }
]

const AGENT_META: Record<string, { title: string; icon: Component }> = {
  nutrition: { title: '营养分析 · 今日', icon: BarChart3 },
  dietPlan: { title: '膳食计划', icon: ListChecks },
  weeklyReport: { title: '健康周报', icon: TrendingUp },
  exercise: { title: '运动建议', icon: Activity }
}

function agentTitle(key: string): string {
  return AGENT_META[key]?.title || 'AI 仪轨结果'
}
function agentIcon(key: string): Component {
  return AGENT_META[key]?.icon || Sparkles
}
/* 仪轨卡头部已展示标题，正文中去掉首行的「[图表] **xxx**」标记 */
function stripAgentHeader(text: string): string {
  return String(text || '').replace(/^\[[^\]]*\]\s*\*\*[^*]+\*\*\s*\n?/, '')
}

/* 报告页带来的徽章：AI 回复完成后自动清除 */
watch(loading, (v) => {
  if (!v && welcomeBadge.value && messages.value.length >= 2) {
    welcomeBadge.value = null
  }
})

const quickQuestions = [
  '根据我的情况，今天吃得怎么样？',
  '我想减肥，可以给我一些饮食建议吗？',
  '我的 BMI 是否正常？需要注意什么？',
  '请分析我今日的营养摄入是否均衡'
]

const ask = (q: string) => {
  input.value = q
  handleSend()
}

/* 双层发送：
 * - displayText: 用户气泡里看到的简洁问题
 * - actualQuestion: 真正发给 AI 的完整 prompt（含数据/知识库）
 * - report_context: （可选）来自健康报告的结构化数据；后端走 report 专属云端模板，不再双层包装 qa
 * 普通调用只传 displayText，实际发送内容 = displayText。
 * 报告页带过来的上下文会传 { displayText, actualQuestion, report_context, high_performance } 四个值。
 */
const pendingReportContext = ref<any>(null)
const pendingHighPerformance = ref<boolean | null>(null)

/* ---------- P3-P3 多模态：图片 / 语音状态 ---------- */
/** 待发送图片（压缩后的 dataURL，MV3 单图） */
const imageData = ref<string | null>(null)
const imageBusy = ref(false)
const fileInput = ref<HTMLInputElement | null>(null)
/** 语音识别中 */
const micOn = ref(false)
/** 多模态操作提示（识别态 / 意图结果 / 降级说明） */
const multimodalHint = ref<string | null>(null)
/**
 * P3-P3 语音贯通：语音预览承诺的能力（{ capability, slots?, goal? }）。
 * 识别出来后暂存，用户点发送时随请求回传 —— AI 侧直接采纳（省一次本地判定，
 * 且"预览即承诺"）；用户改了文本则立即作废（见下方 watch）。
 */
const voiceCapabilityHint = ref<Record<string, any> | null>(null)
/** 语音归一化后的文本：用于判断用户是否改动过（改动即弃用 hint） */
const voiceNormalizedText = ref<string>('')
watch(input, (val) => {
  if (voiceCapabilityHint.value && String(val || '').trim() !== voiceNormalizedText.value) {
    voiceCapabilityHint.value = null
    voiceNormalizedText.value = ''
  }
})

/* ===== P3-P2 主动提醒（Web 横幅）===== */
/** 当前可见的主动提醒（/ai/proactive/notifications，服务端已过频控/去重/回滚门） */
const proactiveBanners = ref<any[]>([])
/** 是否已开启主动提醒（opt-in） */
const proactiveOptIn = ref<boolean>(false)
/** 主动提醒操作反馈（开启失败 / 忽略失败回滚提示），空串不显示 */
const proactiveHint = ref<string>('')
const proactiveHintErr = ref<boolean>(false)
/** 服务端是否要求显式 opt-in */
const proactiveOptInRequired = ref<boolean>(true)
const proactiveEnabled = ref<boolean>(true)
const proactiveBusy = ref<boolean>(false)

/** 统一解包：Java ApiResponse 套 ai_service success 包装（与 voiceIntent 同款防御式取法） */
const extractAiData = (res: any) => res?.data?.data ?? res?.data ?? res ?? {}

/** 拉取主动提醒。失败静默 —— 横幅绝不打断聊天主链路。 */
const loadProactive = async (force = false) => {
  try {
    const res: any = await api.ai.proactiveNotifications(force)
    const payload = extractAiData(res)
    if (payload.enabled !== undefined) proactiveEnabled.value = !!payload.enabled
    if (payload.opt_in_required !== undefined) proactiveOptInRequired.value = !!payload.opt_in_required
    proactiveOptIn.value = !!payload.opt_in
    proactiveBanners.value = Array.isArray(payload.notifications) ? payload.notifications : []
  } catch { /* 静默降级：拿不到提醒就不显示 */ }
}

/* ===== P2 长期记忆管理（D4：可见即可控）=====
 * 记忆此前只在 prompt 里生效，用户看不见也改不了 —— 记错了无从纠正。
 * 这里把"AI 记住的我"摆到侧栏：看得见、能补充、能删（删除=退休，
 * 走 ai_service 的 retire，注入与检索立即不再命中）。
 */
const memItems = ref<any[]>([])
const memLoading = ref(false)
const memBusy = ref(false)
const memDraft = ref('')
const memKind = ref('preference')
/* P1 待确认候选：抽取只入 pending，用户点「记住」才成为记忆事实 */
const pendingItems = ref<any[]>([])
const pendingLoading = ref(false)
const pendingBusy = ref('')
const pendingEditId = ref('')
const pendingEditText = ref('')

const memKindLabel = (kind: string) => ({
  preference: '偏好', constraint: '禁忌', habit: '习惯',
  goal: '目标', health: '健康',
}[kind] || '记忆')

/** 候选来源：与 ai_service 的 source 机器码一一对应，未知来源原样展示。 */
const memorySourceLabel = (source?: string) => ({
  weekly_report_edit: '周报编辑',
  advice_adopted: '建议采纳',
  diet_record: '记录确认',
  chat: '对话原话',
  chat_statement: '对话原话',
  manual: '手动添加',
}[String(source || '')] || '任务')

/** 任务编号缩写：候选卡片只需看出"来自哪次任务"。 */
const shortId = (id?: string) => {
  const text = String(id || '')
  return text.length > 10 ? `${text.slice(0, 6)}…${text.slice(-4)}` : text
}

// 记忆面板按登录态归属：请求发出时记下身份代际，回来时身份已变就丢弃，
// 避免切账号瞬间旧账号的候选/记忆覆盖新账号（来源信息跟着错）。
const loadPending = async () => {
  const generation = getIdentityGeneration()
  pendingLoading.value = true
  try {
    const res: any = await api.ai.memoryCandidates('pending')
    if (generation !== getIdentityGeneration()) return
    const payload = res?.data?.data ?? res?.data ?? res ?? {}
    pendingItems.value = Array.isArray(payload.candidates) ? payload.candidates : []
  } catch {
    if (generation === getIdentityGeneration()) pendingItems.value = []
  } finally {
    if (generation === getIdentityGeneration()) pendingLoading.value = false
  }
}

const loadMemories = async () => {
  const generation = getIdentityGeneration()
  memLoading.value = true
  try {
    const [res] = await Promise.all([
      api.ai.memoryList({ status: 'active' }),
      loadPending(),
    ])
    if (generation !== getIdentityGeneration()) return
    const payload = res?.data?.data ?? res?.data ?? res ?? {}
    memItems.value = Array.isArray(payload.memories) ? payload.memories : []
  } catch {
    if (generation === getIdentityGeneration()) memItems.value = []
  } finally {
    if (generation === getIdentityGeneration()) memLoading.value = false
  }
}

/** 记住一条候选；带编辑内容即「编辑后记住」 */
const confirmPending = async (c: any, content?: string) => {
  const id = c.id
  if (!id || pendingBusy.value) return
  const generation = getIdentityGeneration()
  pendingBusy.value = id
  try {
    await api.ai.memoryCandidateConfirm(id, content ? { content } : undefined)
    if (generation !== getIdentityGeneration()) return
    pendingItems.value = pendingItems.value.filter(x => x.id !== id)
    pendingEditId.value = ''
    pendingEditText.value = ''
    await loadMemories()
  } catch {
    /* 静默：确认失败保持候选，用户可重试 */
  } finally {
    pendingBusy.value = ''
  }
}

/** 忽略候选：只留审计，不产生记忆事实 */
const rejectPending = async (c: any) => {
  const id = c.id
  if (!id || pendingBusy.value) return
  const generation = getIdentityGeneration()
  pendingBusy.value = id
  try {
    await api.ai.memoryCandidateReject(id, '用户忽略')
    if (generation !== getIdentityGeneration()) return
    pendingItems.value = pendingItems.value.filter(x => x.id !== id)
  } catch {
    await loadPending()
  } finally {
    pendingBusy.value = ''
  }
}

const startEditPending = (c: any) => {
  pendingEditId.value = c.id
  pendingEditText.value = String(c.content || '')
}

const saveEditPending = async (c: any) => {
  const text = pendingEditText.value.trim()
  if (!text) return
  await confirmPending(c, text)
}

const addMemory = async () => {
  const content = memDraft.value.trim()
  if (!content || memBusy.value) return
  memBusy.value = true
  try {
    await api.ai.memoryAdd(content, memKind.value)
    memDraft.value = ''
    await loadMemories()
  } catch {
    /* 静默：补充记忆失败不影响对话 */
  } finally {
    memBusy.value = false
  }
}

/** 删除 = 退休（幂等；退休后不再注入，也不再被冷层检索命中） */
const retireMemory = async (m: any) => {
  memItems.value = memItems.value.filter(x => x.id !== m.id)
  try {
    await api.ai.memoryRetire(m.id)
  } catch {
    await loadMemories()  // 失败就拉回真实状态，别让用户以为删掉了
  }
}

/* ===== 07 §5 多分支：对话回溯 ===== */
const capLabel = (cap: string) => ({
  diet: '膳食', exercise: '运动', weekly: '周报',
  nutrition: '营养', food_recommend: '菜谱',
}[cap] || cap)

const snippet = (text: string) => {
  const t = String(text || '').replace(/\s+/g, ' ').trim()
  return t.length > 30 ? t.slice(0, 30) + '…' : t
}

/** 拉取当前会话的回答树（只读，失败静默） */
const loadTurns = async () => {
  if (!currentConversationId.value) { historyTurns.value = []; return }
  historyLoading.value = true
  try {
    const res: any = await api.ai.conversationTurns(currentConversationId.value)
    const payload = res?.data?.data ?? res?.data ?? res ?? {}
    const turns = Array.isArray(payload.turns) ? payload.turns : []
    // 仅展示 assistant 回答（用户轮只用于构建树，不单列）
    historyTurns.value = turns.filter((t: any) => t.role === 'assistant')
  } catch {
    historyTurns.value = []
  } finally {
    historyLoading.value = false
  }
}

/**
 * 刷新后恢复会话：先取回上次的 conversation_id，再从服务端轮次存档重建消息。
 *
 * 只恢复文本轮次；写回卡 / 任务卡是"当场操作态"，不在存档里，也不伪造。
 * 取不到存档（服务未就绪 / 会话过期）时清掉本地 id，避免每轮都去问一个死会话。
 */
async function restoreConversation(cid: string) {
  currentConversationId.value = cid
  historyLoading.value = true
  try {
    const res: any = await api.ai.conversationTurns(cid)
    const payload = res?.data?.data ?? res?.data ?? res ?? {}
    const turns = Array.isArray(payload.turns) ? payload.turns : []
    historyTurns.value = turns.filter((t: any) => t.role === 'assistant')
    if (!turns.length) {
      currentConversationId.value = null
      removeCache(CONVERSATION_CACHE_KEY)
      return
    }
    if (!messages.value.length) {
      messages.value = turns.map((t: any) => ({
        role: t.role === 'user' ? 'user' : 'ai',
        content: String(t.content || ''),
      }))
    }
  } catch {
    // 存档暂时取不到：保留 id，后续提问仍可续写；不伪造任何消息
  } finally {
    historyLoading.value = false
  }
}

/** 引用某条历史回答：把「#编号 」前缀塞进输入框，随发送回传 ref_seq */
const quoteTurn = (seq: number) => {
  if (!input.value.startsWith(`#${seq} `)) {
    input.value = `#${seq} ` + input.value
  }
  nextTick(() => inputEl.value?.focus())
}

/** 开启主动提醒（opt-in）并立即触发一次评估 */
const enableProactive = async () => {
  if (proactiveBusy.value) return
  proactiveBusy.value = true
  try {
    await api.ai.proactiveOptIn(true)
    proactiveOptIn.value = true
    proactiveHint.value = ''
    await loadProactive(true)
  } catch {
    // 原来完全静默：按钮不变、无提示，用户不知道失败了也不会重试
    proactiveHintErr.value = true
    proactiveHint.value = '开启失败，请稍后重试'
  } finally { proactiveBusy.value = false }
}

/** 知道了：仅隐藏本条横幅（内容层不动——提醒本身没错） */
const dismissNotification = async (n: any) => {
  const backup = proactiveBanners.value
  // 乐观移除（交互立即响应）
  proactiveBanners.value = backup.filter(x => x.notification_id !== n.notification_id)
  try {
    await api.ai.proactiveAction(n.notification_id, 'dismiss')
  } catch {
    // 失败回滚：服务端没记住"已忽略"，下次还会推这条——不还原的话
    // 用户以为已忽略，实际横幅会反复出现（2026-10-18 U 线审计）
    proactiveBanners.value = backup
    proactiveHintErr.value = true
    proactiveHint.value = '忽略失败，请重试'
  }
}

/** 撤回：过回滚门（P3-P0），内容层标记 recalled，后续任何渠道不再展示 */
const recallNotification = async (n: any) => {
  proactiveBanners.value = proactiveBanners.value.filter(x => x.notification_id !== n.notification_id)
  try { await api.ai.proactiveAction(n.notification_id, 'recall', '用户撤回') } catch { /* 静默 */ }
}
const handleSend = async (override?: { displayText?: string; actualQuestion?: string; report_context?: any; high_performance?: boolean } | Event) => {
  if (loading.value) return
  // 表单 @submit.prevent="handleSend" 会把 SubmitEvent 当第一个参数传入，这里判空忽略
  const o = (override && typeof override === 'object' && ('displayText' in override || 'actualQuestion' in override || 'report_context' in override))
    ? (override as { displayText?: string; actualQuestion?: string; report_context?: any; high_performance?: boolean })
    : undefined
  const displayText = (o?.displayText ?? input.value).trim()
  if (!displayText) return
  // 07 §5 多分支回溯：用户以 #编号 开头表示"引用历史回答 #N"
  let refSeq: number | null = null
  const refMatch = displayText.match(/^#(\d+)\s*/)
  if (refMatch) refSeq = parseInt(refMatch[1], 10)
  const rawQuestion = refMatch ? displayText.slice(refMatch[0].length).trim() : displayText
  const actualQuestion = (o?.actualQuestion ?? rawQuestion).trim()
  const reportCtx = o?.report_context ?? pendingReportContext.value
  const highPerf = o?.high_performance ?? pendingHighPerformance.value ?? userStore.highPerformance
  // 本次用完清空，避免后续普通咨询继续带 report_ctx
  pendingReportContext.value = null
  pendingHighPerformance.value = null
  if (!o) input.value = ''
  messages.value.push({ role: 'user', content: displayText })
  loading.value = true
  // 预置 AI 消息气泡，流式逐字更新
  messages.value.push({ role: 'ai', content: '' })
  const aiIdx = messages.value.length - 1
  try {
    await new Promise<void>((resolve, reject) => {
      const opts: {
        high_performance?: boolean
        report_context?: any
        images?: string[]
        capability_hint?: Record<string, any> | null
        ref_seq?: number
        conversation_id?: string
      } = { high_performance: highPerf }
      // 续写同一会话：否则每轮都会新建 conversation_id，刷新后无从恢复历史。
      // 报表分析走一次性的 report_* 会话，不并入日常对话。
      if (currentConversationId.value && reportCtx == null) {
        opts.conversation_id = currentConversationId.value
      }
      if (reportCtx != null) opts.report_context = reportCtx
      // P3-P3 多模态：有图片时随请求发送（压缩后的 dataURL）
      if (imageData.value) opts.images = [imageData.value]
      // P3-P3 语音贯通：语音预览承诺的能力（用户改过文本的话 watch 已作废）
      if (voiceCapabilityHint.value) opts.capability_hint = voiceCapabilityHint.value
      // 07 §5 多分支回溯：引用历史回答时把 #编号 回传后端，后端并回待发消息
      if (refSeq != null) opts.ref_seq = refSeq
      voiceCapabilityHint.value = null
      voiceNormalizedText.value = ''
      api.ai.consultStream(actualQuestion, {
        onThinking: () => {
          if (!messages.value[aiIdx].content) {
            messages.value[aiIdx].content = '正在思考...'
          }
        },
        onDelta: (content: string) => {
          const cur = messages.value[aiIdx].content
          messages.value[aiIdx].content = cur === '正在思考...' ? content : cur + content
        },
        onTrace: (traceId: string) => {
          // 把本次链路 traceId 挂到 AI 消息上，用户点👍/👎时随反馈一起提交，
          // 后端据此把反馈归因到"哪次检索、哪版 prompt、哪个 route"。
          messages.value[aiIdx].traceId = traceId
          messages.value[aiIdx].question = displayText
        },
        onDone: (payload: any) => {
          // done 事件 payload 为 AI 服务完整结果
          const response = payload?.response || payload?.content || ''
          const recordId = payload?.recordId || payload?.conversation_id
          if (response && messages.value[aiIdx].content === '正在思考...') {
            messages.value[aiIdx].content = response
          } else if (response) {
            // 流式增量已推送，若 done 带完整文本则以其为准（更完整）
            messages.value[aiIdx].content = response
          }
          if (recordId) {
            messages.value[aiIdx].recordId = recordId
            // 07 §5 多分支回溯：记录会话 id，拉取本会话回答树供后续引用
            currentConversationId.value = String(recordId)
            // 续存到本地：刷新后按同一个 id 恢复轮次，而不是从空白开始
            setCache(CONVERSATION_CACHE_KEY, currentConversationId.value, CONVERSATION_CACHE_TTL_MIN)
            loadTurns()
          }
          const snapshot = payload?.snapshot
          if (snapshot) lastSnapshot.value = snapshot
          // P3-P1：任务卡随 done 下发（建卡/改卡/取消都携带最新版本）；
          // Java 层对 done 只做黑名单剥离，task_card 为未知字段、原样透传
          if (payload?.task_card) messages.value[aiIdx].taskCard = payload.task_card
          // F-6：写回提议卡（同样经 done 事件透传）。挂载时置 pending，
          // 点确认/忽略后本地置终态，不再重复提交。
          if (payload?.write_proposal) {
            // 同一句重复发送：已有一张还没处理的同文提议卡时不再建第二张卡/第二个任务
            // （后端另有短窗口去重兜底，这里先避免用户看到两条"待确认"）。
            const duplicated = messages.value.some(
              (m) => m.writeProposal &&
                m.writeProposal.state === 'pending' &&
                m.writeProposal.message === actualQuestion,
            )
            if (duplicated) {
              messages.value[aiIdx].content +=
                '\n\n> 与上一条相同的记录请求，已合并到上一条提议，不重复创建任务。'
            } else {
              const proposal = {
                ...payload.write_proposal,
                state: 'pending' as const,
                message: actualQuestion,
              }
              messages.value[aiIdx].writeProposal = proposal
              void startDietForProposal(proposal, actualQuestion)
            }
          }
          resolve()
        },
        onError: (message: string) => {
          messages.value[aiIdx].content = '[错误] ' + message
          resolve()
        }
      }, opts)
    })
  } catch (e: any) {
    const msg =
      e?.response?.data?.message ||
      e?.message ||
      '发送失败，请检查网络或稍后再试'
    messages.value[aiIdx].content = '[错误] ' + msg
  } finally {
    loading.value = false
    // 本轮已发送/已完成：清掉图片与多模态提示（下一问重新选择）
    imageData.value = null
    multimodalHint.value = null
  }
  // P3-P2：每轮对话后刷新主动提醒（系统可根据最新数据主动说话）
  loadProactive()
}

/* ===== 反馈（数据飞轮入口） ===== */
/* 归因选项：点👎时展开，每个选项指向一个具体排查动作（与后端 feedback/store.py 对齐） */
const FEEDBACK_REASONS = [
  { value: 'accuracy',  label: '答得不对 / 不准确' },
  { value: 'relevance', label: '不相关 / 答非所问' },
  { value: 'vague',     label: '太笼统 / 没用' },
  { value: 'blocked',   label: '被拦掉了 / 提示安全' },
  { value: 'slow',      label: '太慢' },
  { value: 'other',     label: '其他' },
] as const

/* P3-P1 任务卡展示辅助（纯展示，无副作用） */
const TASK_STATUS_LABELS: Record<string, string> = { active: '进行中', cancelled: '已取消', completed: '已完成' }
const taskStatusLabel = (s: string) => TASK_STATUS_LABELS[s] || s
const taskDone = (card: any) => ((card?.items || []) as any[]).filter((i) => String(i?.content || '').trim()).length
const taskProgress = (card: any) => {
  const total = (card?.items || []).length
  return total ? Math.round((taskDone(card) / total) * 100) : 0
}

/* ---------- F-6 写回提议：确认 / 忽略（两段式，前端只发确认信号） ---------- */
const writingBack = ref(false)
const { load: reloadMealSnapshot } = useMealSnapshotRecovery(id => api.diet.analyzeMeal(id))
const openDietRunId = ref('')
const stopMealIdentityWatch = onIdentityChange(() => {
  messages.value = []
  historyTurns.value = []
  currentConversationId.value = null
  lastSnapshot.value = null
  writingBack.value = false
  // 切身份：周报抽屉立刻关闭，旧任务的 run_id 不留在界面上
  openWeeklyRunId.value = ''
  openWeeklyRelationId.value = null
  // 记忆候选/记忆事实都按登录态归属：先清空旧账号的展示，再按新身份重拉
  memItems.value = []
  pendingItems.value = []
  pendingBusy.value = ''
  pendingEditId.value = ''
  pendingEditText.value = ''
  if (getCurrentUserId() != null) {
    void loadMemories()
  }
})
onScopeDispose(stopMealIdentityWatch)

type WriteProposal = NonNullable<(typeof messages.value)[number]['writeProposal']>

/**
 * 写回提议出现后，同时在服务端发起一次真实饮食协调任务。
 *
 * <p>协调任务只做解析与展示：食记不写库；真正落库仍由用户点确认后走既有
 * Java 写接口。创建失败只标记在这张卡上，不影响用户继续确认写库。</p>
 */
async function startDietForProposal(p: WriteProposal, message: string): Promise<void> {
  if (p.dietRunId || !String(p.connector || '').includes('diet')) {
    return
  }
  const generation = getIdentityGeneration()
  p.dietRunError = undefined
  try {
    const token = typeof p.params?.client_token === 'string' ? p.params.client_token : undefined
    const run = await startDietRun({ message, client_token: token })
    if (generation !== getIdentityGeneration()) return
    p.dietRunId = run.run_id
    // run 创建可能晚于用户确认：确认已拿到 meal_id 时补交接。
    if (p.mealId != null) void attachDietForProposal(p)
  } catch (e: any) {
    if (generation !== getIdentityGeneration()) return
    p.dietRunError = e?.response?.data?.message || e?.message || '饮食协调任务创建失败'
  }
}

/** 已保存餐次交给量衡；失败只说"未能接续"，不把已保存的餐次说成失败。 */
async function attachDietForProposal(p: WriteProposal): Promise<void> {
  if (!p.dietRunId || p.mealId == null || p.dietAttached) {
    return
  }
  const generation = getIdentityGeneration()
  try {
    // 最终确认值一并交给任务审计：估算与用户改过的值要能区分，不混为一谈。
    // 名称带上用户选定的候选/变体名，避免办公室上下文退回基础食物名。
    const items = (p.items || []).map((it) => ({
      food_id: it.food_id ?? null,
      food_name: it.food_name,
      matched_name: it.matched_name || null,
      eat_weight: it.eat_weight ?? null,
      weight_source: it.weight_source || 'unspecified',
    }))
    await attachDietMeal(p.dietRunId, p.mealId, items)
    if (generation !== getIdentityGeneration()) return
    p.dietAttached = true
    p.dietAttachError = undefined
  } catch (e: any) {
    if (generation !== getIdentityGeneration()) return
    p.dietAttachError = e?.response?.data?.message || e?.message || '营养任务未能接续（餐次已保存）'
  }
}

/* ---------- A3 个人周报：对话卡 + 知衡抽屉（状态全部来自服务端） ---------- */
const weeklyBusy = ref(false)
const openWeeklyRunId = ref('')
const openWeeklyRelationId = ref<number | null>(null)
const weeklyEndDate = ref('')

/** 代管中必须走 relationId 入口：本人入口只认 JWT principal，不会切到被代管人。 */
async function resolveWeeklyRelation(): Promise<{ relationId: number | null; error?: string }> {
  const wardId = resolveActAsUserId()
  if (wardId == null) {
    return { relationId: null }
  }
  try {
    const list: any = await api.relation.myWards()
    const rows: any[] = Array.isArray(list) ? list : []
    const row = rows.find((r) => (r?.wardId ?? r?.ward_id) === wardId)
    const relationId = row?.relationId ?? row?.relation_id
    if (relationId == null) {
      return { relationId: null, error: '未找到与当前代管对象的关系，无法生成周报。' }
    }
    return { relationId: Number(relationId) }
  } catch (e: any) {
    return { relationId: null, error: e?.response?.data?.message || '读取代管关系失败，无法生成周报。' }
  }
}

/** 发起一次真实周报任务；run_id 原样保留在对话卡上。 */
async function startWeeklyTask(): Promise<void> {
  if (weeklyBusy.value) return
  weeklyBusy.value = true
  messages.value.push({ role: 'user', content: '生成本周健康周报（独立任务）' })
  const generation = getIdentityGeneration()
  try {
    const relation = await resolveWeeklyRelation()
    if (relation.error) {
      messages.value.push({ role: 'ai', content: '周报任务未创建，原因如下：', weeklyRunError: relation.error })
      return
    }
    const payload: { timezone?: string; end_date?: string } = {}
    if (weeklyEndDate.value) payload.end_date = weeklyEndDate.value
    const run = await startWeeklyRun(payload, relation.relationId)
    if (generation !== getIdentityGeneration()) return
    messages.value.push({
      role: 'ai',
      content: '已创建独立的个人周报任务（不写餐次、不触发订阅投递）。',
      weeklyRun: { runId: run.run_id, relationId: relation.relationId, view: run },
    })
  } catch (e: any) {
    if (generation !== getIdentityGeneration()) return
    messages.value.push({
      role: 'ai',
      content: '周报任务未创建，原因如下：',
      weeklyRunError: weeklyFailure(e).text,
    })
  } finally {
    if (generation === getIdentityGeneration()) weeklyBusy.value = false
  }
}

function openWeekly(runId: string, relationId: number | null): void {
  openWeeklyRelationId.value = relationId
  openWeeklyRunId.value = runId
}

/** 抽屉里刷新/恢复后回写对话卡，避免两处状态不一致。 */
function syncWeeklyCard(view: WeeklyRunView): void {
  const card = messages.value.find((m) => m.weeklyRun?.runId === view.run_id)
  if (card?.weeklyRun) {
    card.weeklyRun.view = view
  }
}

/**
 * 周报补充说明已生成待确认候选：立刻从服务端重拉候选列表，
 * 让右侧「AI 记住的我」出现带 run_id / source 的条目，而不是只停在抽屉文案。
 */
async function onWeeklyNoted(): Promise<void> {
  await loadPending()
}

/** 沿用原 run_id 继续处理：不新建任务，只补失败/未执行的步骤。 */
async function continueWeekly(m: (typeof messages.value)[number]): Promise<void> {
  const card = m.weeklyRun
  if (!card || weeklyBusy.value) return
  weeklyBusy.value = true
  const generation = getIdentityGeneration()
  try {
    const run = await recoverWeeklyRun(card.runId, card.relationId)
    if (generation !== getIdentityGeneration()) return
    card.view = run
  } catch (e: any) {
    if (generation !== getIdentityGeneration()) return
    m.weeklyRunError = weeklyFailure(e).text
  } finally {
    if (generation === getIdentityGeneration()) weeklyBusy.value = false
  }
}

/** 有任一条解析不到 → 整批不可提交（后端也会再校验一次，前端只是提前拦住） */
function isWriteBlocked(p: WriteProposal): boolean {
  return !!(p.blocked && p.blocked.length)
}

/** 候选未选定前不允许确认（不替用户猜食物；多条明细逐条检查） */
function canConfirmWrite(p: WriteProposal): boolean {
  if (isWriteBlocked(p)) return false
  if (p.items && p.items.length) {
    // 食物必须选定，且每条都要有有效克重：份量口径未选的条目不可保存。
    return p.items.every((it) => {
      if (!it.food_id) return false
      const w = it.eat_weight
      return typeof w === 'number' && w > 0 && w <= 5000
    })
  }
  if (p.candidates && p.candidates.length && !p.params?.food_id) return false
  return true
}

/* ---------- 写回卡片展示：唯一派生入口 ----------
 * 状态、摘要、明细、影响范围都从"当前提议数据"派生，不再各自维护一份文案。
 * 之前的问题正是：选候选 / 改份量 / 删除只改了数据或只改了其中一块文案，
 * 卡片上另一块仍停留在提议下发时的快照（"已记录"、旧份量、原明细）。
 */
type WpItem = NonNullable<WriteProposal['items']>[number]

/** 摘要前缀沿用后端下发的"餐次 · 日期："，避免前端另造一套措辞 */
function wpPrefix(p: WriteProposal): string {
  const s = String(p.summary || '')
  const i = s.indexOf('：')
  if (i > 0) return s.slice(0, i + 1)
  return p.params?.meal_type ? `${p.params.meal_type}：` : ''
}

/** 单条明细文案：与后端 _diet_item_summary 同口径 */
function wpItemText(it: WpItem): string {
  const name = it.food_name || '未识别的食物'
  const weight = it.eat_weight
  let amount = '份量待确认'
  if (typeof weight === 'number') {
    amount = it.weight_source === 'estimated' && it.amount_text
      ? `${it.amount_text}≈${weight}g（估算）`
      : `${weight}g`
  }
  const label = it.match_label || ''
  const matched = it.matched_name || ''
  const tag = matched && matched !== name ? `${label}→${matched}` : label
  return tag ? `${name} ${amount}（${tag}）` : `${name} ${amount}`
}

/** 已记录后明细行以服务端实算快照为准：改份量后不能还停在提议时的旧值 */
function wpStoredItem(p: WriteProposal, i: number) {
  const r = p.result?.items
  if (p.state !== 'done' || !r || !p.items || r.length !== p.items.length) return null
  return r[i]
}

function wpItemName(it: WpItem, i: number, p: WriteProposal): string {
  const stored = wpStoredItem(p, i)
  // 名称只有一个来源：已保存看服务端快照；未保存看用户选定的候选/变体名
  return (stored && stored.food_name) || it.matched_name || it.food_name || '未识别的食物'
}

function wpItemWeight(it: WpItem, i: number, p: WriteProposal): number | null {
  const stored = wpStoredItem(p, i)
  const w = stored ? stored.eat_weight_g : it.eat_weight
  return typeof w === 'number' ? w : null
}

/** 份量展示：估算值必须带"≈ 与（估算）"，和用户亲口给的克重区分开 */
function wpItemAmountLabel(it: WpItem, i: number, p: WriteProposal): string {
  const w = wpItemWeight(it, i, p)
  if (w == null) return p.state === 'pending' && it.needs_portion_confirm ? '份量待确认' : ''
  if (p.state === 'pending' && it.weight_source === 'estimated' && it.amount_text) {
    return `${it.amount_text} ≈ ${w}g（估算）`
  }
  if (p.state === 'pending' && it.weight_source === 'user') return `${w}g（你填）`
  return `${w}g`
}

/** 份量口径：用户选"1片=50g/25g"等常见规格。
 *  这是折算口径而非亲填克重，weight_source 仍为 estimated，直到用户手改数字。 */
function selectItemPortion(
  p: WriteProposal,
  item: WpItem,
  opt: { grams: number; per_piece_grams?: number; label: string },
) {
  if (writingBack.value || p.state !== 'pending') return
  const grams = Math.round(Number(opt.grams))
  if (!Number.isFinite(grams) || grams <= 0) return
  item.eat_weight = Math.min(5000, grams)
  item.weight_source = 'estimated'
  item.weight_basis = `${opt.label}（估算，可改）`
}

/** 估算依据（按 1 个≈50g 折算…）：只在还没确认、且仍是估算时展示 */
function wpItemBasis(it: WpItem, p: WriteProposal): string {
  if (p.state !== 'pending' || it.weight_source !== 'estimated') return ''
  return it.weight_basis || ''
}

function wpItemSourceHint(it: WpItem): string {
  if (it.weight_source === 'user') return '已按你填写的克重'
  if (it.weight_source === 'estimated') return '当前是估算值，改完以你的值为准'
  if (it.weight_source === 'stated') return '句中已给克重'
  return ''
}

/** 确认前改重量：改后的值直接进入写库载荷与营养快照 */
function setItemWeight(
  p: WriteProposal,
  item: WpItem,
  ev: Event,
) {
  if (writingBack.value || p.state !== 'pending') return
  const el = ev.target as HTMLInputElement
  const raw = Number(el.value)
  if (!Number.isFinite(raw) || raw <= 0) {
    el.value = item.eat_weight != null ? String(item.eat_weight) : ''
    return
  }
  item.eat_weight = Math.min(5000, Math.round(raw))
  item.weight_source = 'user'
  item.weight_basis = '你填写的克重'
  el.value = String(item.eat_weight)
}

/** 生熟/品种变体：只改这一条的食物条目，克重与用户修改保持不变 */
function selectItemVariant(
  p: WriteProposal,
  item: WpItem,
  v: { food_id: number; food_name: string },
) {
  if (writingBack.value || p.state !== 'pending') return
  item.food_id = v.food_id
  item.matched_name = v.food_name
  item.match_label = '已选变体'
}

function wpSummary(p: WriteProposal): string {
  if (p.deleted) return '这一餐已删除'
  const prefix = wpPrefix(p)
  // 已记录：以服务端实算快照为准（改份量/换食物后随之更新）
  if (p.state === 'done') {
    if (p.result?.items?.length) {
      let s = prefix + p.result.items
        .map((it) => `${it.food_name || '未命名食物'} ${fmtNutrient(it.eat_weight_g)}g`)
        .join('；')
      const cal = p.result.nutrition?.totals?.calorie
      if (cal !== null && cal !== undefined) s += `；合计 ${fmtNutrient(cal)} kcal`
      return s
    }
    if (p.items?.length) return prefix + p.items.map(wpItemText).join('；')
    if (p.params?.food_name) {
      const w = p.params?.eat_weight
      return prefix + `${p.params.food_name}${w != null ? ` ${w}g` : ''}`
    }
    return p.summary || ''
  }
  // 待确认：候选选定后立即消失"待选择"，份量/食物名同步跟随
  if (p.items?.length) {
    let s = prefix + p.items.map(wpItemText).join('；')
    const pending = p.items.filter((it) => it.candidates?.length && !it.food_id).length
    if (pending) s += `；${pending} 条食物待选择`
    const portion = p.items.filter((it) => it.needs_portion_confirm && it.eat_weight == null).length
    if (portion) s += `；${portion} 条份量待确认`
    return s
  }
  if (p.candidates?.length && p.params?.food_id) {
    const w = p.params?.eat_weight
    return prefix + `${p.params.food_name || '已选食物'}${w != null ? ` ${w}g` : ''}（已选定）`
  }
  return p.summary || ''
}

/** 卡片状态：删除是终态，必须压过"已记录"，否则用户会看到库已删、卡还在说已记录 */
function wpState(p: WriteProposal): { cls: string; text: string } {
  if (p.deleted) return { cls: 'dismissed', text: '已删除' }
  if (p.conflict) return { cls: 'failed', text: '内容不一致' }
  if (p.state === 'failed') return { cls: 'failed', text: '记录失败' }
  if (isWriteBlocked(p)) return { cls: 'failed', text: '无法记录' }
  if (p.state === 'done') return { cls: 'done', text: '已记录' }
  if (p.state === 'dismissed') return { cls: 'dismissed', text: '已忽略' }
  return { cls: '', text: '待确认' }
}

/** 已删除后不再展示原明细（删除的是这一餐，不是把它标成"另一种已记录"） */
function wpShowItems(p: WriteProposal): boolean {
  return !!p.items?.length && !p.deleted
}

/** 影响范围是"将写入什么"，只在还能确认/重试时展示；落库后由营养结果接管 */
function wpShowImpact(p: WriteProposal): boolean {
  return !!p.impact && !p.deleted && p.state !== 'done' && p.state !== 'dismissed'
}

function selectWriteCandidate(p: WriteProposal, c: { food_id: number; food_name: string }) {
  if (writingBack.value || p.state !== 'pending') return
  p.params.food_id = c.food_id
  p.params.food_name = c.food_name
}

/** 多条明细里的单条候选：只改这一条，其他条不受影响 */
function selectItemCandidate(
  p: WriteProposal,
  item: NonNullable<WriteProposal['items']>[number],
  c: { food_id: number; food_name: string },
) {
  if (writingBack.value || p.state !== 'pending') return
  item.food_id = c.food_id
  item.matched_name = c.food_name
  item.match_label = '已选定'
}

async function confirmWriteProposal(p: WriteProposal) {
  // failed 状态允许重试：params 里的 client_token 不变，写端按 token 去重
  if (writingBack.value || (p.state !== 'pending' && p.state !== 'failed')) return
  if (!canConfirmWrite(p)) return
  const writeEpoch = getIdentityGeneration()
  writingBack.value = true
  p.error = ''
  p.conflict = false
  try {
    const payload: { connector: string; params: Record<string, any>; items?: any[] } = {
      connector: p.connector,
      params: p.params,
    }
    // 多条饮食明细：确认时整批带上；任何一条未选定/解析不到都不会走到这里
    if (p.items && p.items.length) payload.items = p.items
    const res: any = await api.ai.confirmWrite(payload)
    if (writeEpoch !== getIdentityGeneration()) return
    if (res && res.success === false) {
      p.state = 'failed'
      p.error = res.message || '记录失败，请稍后重试'
      return
    }
    p.state = 'done'
    // D2：写回成功后主动失效该日期（含所在月份）的饮食缓存。
    // 饮食页的 fetchTodayMeals 会先读 5 分钟 TTL 缓存，不失效的话用户跳回去
    // 5 分钟内（含 F5）都看不到刚写入的记录，会误判失败并重复记录。
    dietStore.invalidateDietCache(p.params?.eat_date)

    // docs/209：记录成功后立刻用服务端实算的单餐快照展示营养，
    // 不拿前端推算值/默认 0 冒充；取不到就明说"暂时取不到"。
    const mealId = extractConfirmedMealId(res)
    if (mealId) {
      // 先记住 mealId：即使营养快照取失败，删除仍然可用
      p.mealId = mealId
      await reloadMealSnapshot(p)
      // 用户确认真实写库后，把 meal_id 交给协调任务；量衡只读快照，不重复写库。
      void attachDietForProposal(p)
    }
  } catch (e: any) {
    if (writeEpoch !== getIdentityGeneration()) return
    // 失败 ≠ 取消：保留卡片与同一份提议，用户可原地重试
    p.state = 'failed'
    if (isWriteConflict(e)) {
      // 同 token 的内容与上次不同：明确说"不一致"，不显示成功，也不回填旧内容
      p.conflict = true
      p.error = WRITE_CONFLICT_MESSAGE
    } else {
      // D5：不把 axios 的英文原文（Request failed with status code 500）直接给用户
      p.error = writeFailureText(e)
    }
  } finally {
    if (writeEpoch === getIdentityGeneration()) writingBack.value = false
  }
}

function dismissWriteProposal(p: WriteProposal) {
  // 取消只改本地状态、不发请求；服务端不会产生任何写入
  if (p.state !== 'pending' && p.state !== 'failed') return
  p.state = 'dismissed'
}

/* ---------- 记录之后：实算营养 + 改份量/换食物/删除（docs/209） ---------- */

type NutritionSnapshot = NonNullable<WriteProposal['result']>['nutrition']
type EditRow = NonNullable<WriteProposal['editItems']>[number]

/** 空值显示"未知"，绝不把缺失值展示成 0（0 是实测值，会误导） */
function fmtNutrient(v: number | null | undefined): string {
  if (v === null || v === undefined) return '未知'
  const n = Number(v)
  if (!Number.isFinite(n)) return String(v)
  return String(Math.round(n * 10) / 10)
}

/** 食物明细与营养素缺口分开说：明细全记下是好事，不叫"部分数据缺失" */
function foodCoverageText(nut: NutritionSnapshot): string {
  const c = nut?.coverage
  if (!c) return ''
  const total = Number(c.items_total || 0)
  const counted = Number(c.items_counted || 0)
  const unresolved = Number(c.items_unresolved || 0)
  if (unresolved > 0) return `食物明细：${counted}/${total} 条已记录，${unresolved} 条未解析`
  return total > 0 ? `食物明细：${total} 条已全部记录` : ''
}

/** 未读到的营养素按固定顺序点名，不用"部分营养"这类含糊说法 */
const NUTRIENT_ORDER = ['calorie', 'protein', 'fat', 'carb', 'dietFiber', 'calcium', 'dha', 'folicAcid']

function missingNutrientLabels(nut: NutritionSnapshot): string[] {
  const nutrients = nut?.coverage?.nutrients || {}
  return NUTRIENT_ORDER
    .filter((k) => Number(nutrients[k]?.missing || 0) > 0)
    .map((k) => NUTRIENT_LABELS[k] || k)
}

function nutrientCoverageText(nut: NutritionSnapshot): string {
  const missing = missingNutrientLabels(nut)
  return missing.length ? `营养素：未读到 ${missing.join('、')}` : '营养素：全部可计'
}

function calcVersionText(nut: NutritionSnapshot): string {
  const v = nut?.calculation?.calc_version
  return v ? `计算版本 ${v}` : ''
}

function openMealEditor(p: WriteProposal) {
  if (!p.result || p.saving || p.deleting) return
  if (!p.result.items || !p.result.items.length) {
    p.editError = '这条记录没有可编辑的食物明细'
    return
  }
  p.editItems = p.result.items.map((it) => ({
    foodId: it.food_id ?? null,
    foodName: it.food_name || '',
    eatWeight: Number(it.eat_weight_g) || 0,
    keyword: '',
    searching: false,
    results: [],
  }))
  p.editing = true
  p.editError = ''
  p.confirmDelete = false
}

function cancelMealEdit(p: WriteProposal) {
  if (p.saving) return
  p.editing = false
  p.editError = ''
}

function removeEditItem(p: WriteProposal, index: number) {
  if (!p.editItems || p.saving) return
  if (p.editItems.length <= 1) {
    p.editError = '至少保留一个食物；要撤销整餐请用「删除这一餐」'
    return
  }
  p.editItems.splice(index, 1)
  p.editError = ''
}

async function searchEditFood(row: EditRow) {
  const keyword = row.keyword.trim()
  if (!keyword) {
    row.results = []
    return
  }
  try {
    const list: any = await api.food.search(keyword)
    row.results = (Array.isArray(list) ? list : [])
      .map((f: any) => ({
        foodId: Number(f.foodId ?? f.food_id),
        foodName: String(f.foodName ?? f.food_name ?? ''),
      }))
      .filter((f: { foodId: number }) => Number.isFinite(f.foodId))
      .slice(0, 6)
  } catch {
    row.results = []
  }
}

function pickEditFood(row: EditRow, food: EditRow['results'][number]) {
  row.foodId = food.foodId
  row.foodName = food.foodName
  row.searching = false
  row.results = []
}

/** 编辑内容签名：内容不变时复用同一幂等令牌，内容改了换新令牌（docs/221） */
function editSignature(mealType: string, eatDate: string,
                       items: Array<{ foodId: number; eatWeight: number }>): string {
  return `${mealType}|${eatDate}|${items.map(i => `${i.foodId}:${i.eatWeight}`).join(',')}`
}

/** 保存修改：整餐替换由后端一个事务完成，失败不会留下半条改动 */
async function saveMealEdit(p: WriteProposal) {
  if (!p.result || p.saving) return
  const rows = p.editItems || []
  if (!rows.length) {
    p.editError = '至少保留一个食物；要撤销整餐请用「删除这一餐」'
    return
  }
  const items: Array<{ foodId: number; eatWeight: number }> = []
  for (const row of rows) {
    if (!row.foodId) {
      p.editError = '有一条还没选定具体食物'
      return
    }
    const weight = Number(row.eatWeight)
    if (!Number.isFinite(weight) || weight < 1 || weight > 5000) {
      p.editError = '份量需在 1~5000 克之间'
      return
    }
    items.push({ foodId: row.foodId, eatWeight: weight })
  }

  const mealId = p.result.meal_id
  const eatDate = p.result.eat_date
  const mealType = p.result.meal_type
  // docs/221：带着读取时的版本号提交；没有版本号就不发请求，避免退回"静默覆盖"
  const expectedRevision = p.result.revision
  if (expectedRevision === undefined || expectedRevision === null) {
    p.editError = '缺少记录版本号，请刷新后重试'
    return
  }
  const signature = editSignature(mealType, eatDate, items)
  if (!p.editToken || p.editTokenSignature !== signature) {
    p.editToken = newClientToken()
    p.editTokenSignature = signature
  }
  p.saving = true
  p.editError = ''
  try {
    const snapshot = await api.diet.updateMeal(mealId, {
      mealType, eatDate, items, expectedRevision, clientToken: p.editToken,
    })
    p.result = snapshot
    p.mealId = snapshot?.meal_id ?? mealId
    p.editing = false
    p.confirmDelete = false
    p.editToken = undefined
    p.editTokenSignature = undefined
    dietStore.invalidateDietCache(snapshot?.eat_date || eatDate)
  } catch (e: any) {
    if (isMealChanged(e)) {
      // 两个客户端改同一餐：明确告知并拒绝，不覆盖；同时把版本号同步到最新，
      // 用户确认自己的内容后再点保存即可成功，不必整页刷新丢对话。
      p.editError = MEAL_CHANGED_MESSAGE
      try {
        p.result = await api.diet.analyzeMeal(mealId)
        dietStore.invalidateDietCache(eatDate)
      } catch {
        // 同步失败也不影响结论：本次没有写入
      }
      p.editToken = undefined
      p.editTokenSignature = undefined
      return
    }
    // 明确告诉用户"没保存"：后端事务已回滚，旧份量还在
    p.editError = `修改失败，未保存任何改动：${mealWriteFailureText(e)}`
  } finally {
    p.saving = false
  }
}

function requestDeleteMeal(p: WriteProposal) {
  if ((!p.result && !p.mealId) || p.deleting) return
  if (!p.confirmDelete) {
    // 第一次点只进入待确认，避免误触把整餐删掉
    p.confirmDelete = true
    p.editError = ''
    return
  }
  void deleteRecordedMeal(p)
}

async function deleteRecordedMeal(p: WriteProposal) {
  const mealId = p.result?.meal_id ?? p.mealId
  if (!mealId || p.deleting) return
  const eatDate = p.result?.eat_date || p.params?.eat_date
  // docs/221：删除也要带版本号；卡片上没有（例如分析失败）就先读一次最新快照
  let expectedRevision = p.result?.revision
  if (expectedRevision === undefined || expectedRevision === null) {
    try {
      p.result = await api.diet.analyzeMeal(mealId)
      expectedRevision = p.result?.revision
    } catch {
      // 读不到版本号就不发删除请求，避免退回"静默删除"
    }
  }
  if (expectedRevision === undefined || expectedRevision === null) {
    p.editError = '缺少记录版本号，请刷新后重试'
    p.confirmDelete = false
    return
  }
  if (!p.deleteToken) p.deleteToken = newClientToken()
  p.deleting = true
  p.editError = ''
  try {
    // 同一个 token 的重试会被后端识别为同一次删除并回放成功，而不是 404
    await api.diet.deleteMeal(mealId, { expectedRevision, clientToken: p.deleteToken })
    p.deleted = true
    p.editing = false
    p.confirmDelete = false
    p.deleteToken = undefined
    dietStore.invalidateDietCache(eatDate)
  } catch (e: any) {
    if (isMealChanged(e)) {
      // 别人先改过这一餐：拒绝删除并同步最新版本，用户再点一次删除即可
      p.editError = MEAL_CHANGED_MESSAGE
      try {
        p.result = await api.diet.analyzeMeal(mealId)
        dietStore.invalidateDietCache(eatDate)
      } catch {
        // 忽略：本次没有删除
      }
      p.deleteToken = undefined
      p.confirmDelete = false
      return
    }
    // 删除失败时记录仍在：保留卡片，明确提示可重试
    p.editError = `删除失败，这一餐仍然保留：${mealWriteFailureText(e)}`
    p.confirmDelete = false
  } finally {
    p.deleting = false
  }
}

/* ---------- P3-P3 多模态：图片压缩 + 语音识别 ---------- */
const MAX_IMAGE_SIDE = 1024

/** 前端压缩：等比缩到 ≤1024px、JPEG 编码，质量自适应保证 dataURL ≤ ~2MB */
const compressImage = (file: File): Promise<string> =>
  new Promise((resolve, reject) => {
    const img = new Image()
    const objUrl = URL.createObjectURL(file)
    img.onload = () => {
      URL.revokeObjectURL(objUrl)
      const scale = Math.min(1, MAX_IMAGE_SIDE / Math.max(img.width, img.height))
      const w = Math.max(1, Math.round(img.width * scale))
      const h = Math.max(1, Math.round(img.height * scale))
      const canvas = document.createElement('canvas')
      canvas.width = w
      canvas.height = h
      const ctx = canvas.getContext('2d')
      if (!ctx) return reject(new Error('canvas unsupported'))
      ctx.drawImage(img, 0, 0, w, h)
      let quality = 0.85
      let data = canvas.toDataURL('image/jpeg', quality)
      // 压不动就继续降质量 —— 后端还有 4 张上限与请求体限制兜底
      while (data.length > 2_600_000 && quality > 0.4) {
        quality -= 0.15
        data = canvas.toDataURL('image/jpeg', quality)
      }
      resolve(data)
    }
    img.onerror = () => { URL.revokeObjectURL(objUrl); reject(new Error('图片读取失败')) }
    img.src = objUrl
  })

const onPickImage = async (e: Event) => {
  const el = e.target as HTMLInputElement
  const file = el.files?.[0]
  el.value = '' // 允许连续选择同一文件
  if (!file) return
  if (!file.type.startsWith('image/')) { multimodalHint.value = '请选择图片文件（食物照片 / 体检单）'; return }
  imageBusy.value = true
  multimodalHint.value = null
  try {
    imageData.value = await compressImage(file)
    multimodalHint.value = '图片已就绪，发送时会先识别内容'
  } catch {
    multimodalHint.value = '图片处理失败，请换一张试试'
  } finally {
    imageBusy.value = false
  }
}

/**
 * 浏览器 STT → 本地 Ollama 意图分析：识别为结构化意图后填入输入框（确认后发送）。
 * 识别生命周期（能力检测/安全上下文/失败降级）复用 useSpeechRecognition（D2），
 * 这里只保留"识别结果怎么用"——调 voiceIntent 拿能力，并把承诺暂存下来。
 */
const speech = useSpeechRecognition({
  onStart: () => { micOn.value = true; multimodalHint.value = '正在聆听…' },
  onEnd: () => { micOn.value = false },
  onError: (msg) => { micOn.value = false; multimodalHint.value = msg },
  onResult: async (transcript: string) => {
    multimodalHint.value = `识别中：${transcript}`
    try {
      const res: any = await api.ai.voiceIntent(transcript)
      const payload = res?.data?.data ?? res?.data ?? res ?? {}
      const normalized = String(payload.normalized_query || transcript)
      input.value = normalized
      // P0 能力路由：语音识别出能力时提示"将直接执行"（与聊天侧 dispatcher 同源）
      const capLabels: Record<string, string> = {
        diet: '膳食计划', exercise: '运动方案', weekly: '健康周报',
        nutrition: '营养分析', food_recommend: '菜谱推荐',
      }
      const capName = capLabels[String(payload.capability || 'none')]
      const intentLabel = String(payload.intent || '其他')
      const mode = payload.local ? '本地模型' : '兜底透传'
      // 语音贯通：把承诺的能力暂存，发送时随请求回传（AI 层有否决权，不是硬指令）
      const cap = String(payload.capability || 'none')
      if (cap !== 'none') {
        voiceCapabilityHint.value = {
          capability: cap,
          slots: payload.slots && typeof payload.slots === 'object' ? payload.slots : undefined,
          goal: normalized !== transcript ? normalized : undefined,
        }
        voiceNormalizedText.value = normalized
      } else {
        voiceCapabilityHint.value = null
        voiceNormalizedText.value = ''
      }
      multimodalHint.value = capName
        ? `识别为「${capName}」（${mode}）· 已填入输入框，确认后直接执行`
        : `识别为「${intentLabel}」（${mode}）· 已填入输入框，确认后发送`
    } catch {
      input.value = transcript
      multimodalHint.value = `语音内容：${transcript}（意图分析暂不可用，已填入输入框）`
    }
  }
})

/** 语音按钮：聆听中点击即停止（生命周期由 composable 管） */
const toggleVoice = () => speech.toggle()

/**
 * 提交一条回答反馈。
 * - 👍：直接提交 rating=up，随 question/answer 回流 few-shot good 池
 * - 👎：先展开归因选项，选完后提交 rating=down+reason
 * 提交后按钮置灰，一条回答只能反馈一次。
 */
const sendFeedback = async (idx: number, rating: 'up' | 'down', reason?: string) => {
  const m = messages.value[idx]
  if (!m || m.feedback) return
  // 👎 且未选原因：先展开选项，等用户选完再调一次
  if (rating === 'down' && !reason) {
    m.showReasons = true
    return
  }
  if (!m.traceId) return
  try {
    await api.ai.submitFeedback({
      trace_id: m.traceId,
      rating,
      reason: reason || undefined,
      question: m.question || '',
      answer: m.content || '',
      answer_len: (m.content || '').length,
    })
    m.feedback = { rating, reason, ts: Date.now() }
    m.showReasons = false
  } catch {
    // 反馈是旁路信号，失败不打扰用户
  }
}

const runAgent = async (type: string) => {
  if (agentLoading.value) return
  agentLoading.value = type
  try {
    if (type === 'weeklyTask') {
      // 独立周报 run 走自己的卡（run_id + 知衡抽屉），不复用模型文案模板
      await startWeeklyTask()
      return
    }
    let result: any
    switch (type) {
      case 'nutrition':
        messages.value.push({ role: 'user', content: '给我分析一下今天的营养摄入' })
        result = await api.ai.nutritionAnalyze()
        break
      case 'dietPlan':
        messages.value.push({ role: 'user', content: '帮我制定一份膳食计划' })
        result = await api.ai.dietPlan('均衡饮食')
        break
      case 'weeklyReport':
        messages.value.push({ role: 'user', content: '生成本周健康周报' })
        result = await api.ai.weeklyReport()
        break
      case 'exercise':
        messages.value.push({ role: 'user', content: '给我一份运动建议' })
        result = await api.ai.exerciseAdvice()
        break
      default:
        return
    }
    const reply = formatAgentResult(type, result)
    messages.value.push({ role: 'ai', content: reply, agent: type })
  } catch (e: any) {
    const msg = e?.response?.data?.message || e?.message || '功能暂时不可用，请稍后再试'
    messages.value.push({ role: 'ai', content: '[错误] ' + msg })
  } finally {
    agentLoading.value = false
  }
}

const formatAgentResult = (type: string, data: any): string => {
  if (!data) return '暂无数据返回'
  if (data.error) return '[警告] ' + data.error

  switch (type) {
    case 'nutrition': {
      let s = '[图表] **营养分析结果**\n\n'
      if (data.bmr) s += `基础代谢(BMR)：${data.bmr} kcal\n`
      if (data.bmr_status) s += `BMR状态：${data.bmr_status}\n`
      if (data.total_calories) s += `今日摄入：${data.total_calories} kcal\n`
      if (data.recommendations && data.recommendations.length > 0) {
        s += '\n建议：\n'
        data.recommendations.forEach((r: string) => { s += `• ${r}\n` })
      }
      if (data.summary) s += `\n${data.summary}`
      return s
    }
    case 'dietPlan': {
      let s = '[列表] **膳食计划**\n\n'
      if (data.summary) s += `${data.summary}\n\n`
      if (data.plan && Array.isArray(data.plan)) {
        data.plan.forEach((item: any) => {
          s += `· ${item.meal_type || ''}：${item.description || ''}\n`
        })
      }
      if (typeof data.plan === 'string') s += data.plan
      return s
    }
    case 'weeklyReport': {
      let s = '[趋势] **本周健康周报**\n\n'
      if (data.summary) s += `${data.summary}\n\n`
      if (data.details) s += data.details
      return s
    }
    case 'exercise': {
      let s = '[运动] **运动建议**\n\n'
      if (data.summary) s += `${data.summary}\n\n`
      if (data.plan && Array.isArray(data.plan)) {
        data.plan.forEach((item: any) => {
          s += `· ${item.exercise || item.name || ''}：${item.description || item.duration || ''}\n`
        })
      }
      if (typeof data.plan === 'string') s += data.plan
      if (data.recommendations && data.recommendations.length > 0) {
        s += '\n建议：\n'
        data.recommendations.forEach((r: string) => { s += `• ${r}\n` })
      }
      return s
    }
    default:
      return JSON.stringify(data, null, 2)
  }
}

onMounted(async () => {
  userStore.init()
  /* 深链：`?weekly_run=<run_id>` 直接打开知衡周报抽屉（不在本机对话卡上时也能查）。
   * 是否可读仍由服务端判定：越权/撤权会返回 404/403，抽屉如实展示。 */
  const deepRunId = route.query.weekly_run
  if (typeof deepRunId === 'string' && deepRunId) {
    const rel = route.query.weekly_relation
    openWeeklyRelationId.value = typeof rel === 'string' && rel ? Number(rel) : null
    openWeeklyRunId.value = deepRunId
  }
  loadMemories()  // D4：进页面就看到"AI 记住的我"（失败静默）
  /* 刷新恢复：没有待分析的报表上下文时，按上次会话 id 取回轮次存档。
   * 有报表上下文属于"带着新任务进来"，不把旧对话混进来。 */
  const cachedCid = getCache<string>(CONVERSATION_CACHE_KEY)
  if (!sessionStorage.getItem('AI_CONSULT_PENDING_PROMPT') &&
      typeof cachedCid === 'string' && cachedCid) {
    await restoreConversation(cachedCid)
  }
  /* 读取来自周报/月报的待分析上下文，自动作为首条对话流式输出。
   * 采用"双层对话"：
   * - displayText: 展示在用户气泡里的简洁一句话（用户可见）
   * - actualQuestion: 真正发送给后端的消息（简短用户话语即可）
   * - report_context: 结构化报告数据 + 一丢丢知识库，后端直接走 report 云端模板
   */
  const KEY = 'AI_CONSULT_PENDING_PROMPT'
  const raw = sessionStorage.getItem(KEY)
  if (raw) {
    sessionStorage.removeItem(KEY)
    try {
      const ctx = JSON.parse(raw)
      if (ctx && (ctx.prompt || ctx.report_context)) {
        const periodLabel = ctx.period === 'monthly' ? '本月' : '本周'
        const displayText = ctx.displayText || `请帮我分析一下${periodLabel}的健康数据`
        welcomeBadge.value = ctx.period || 'weekly'
        // 如果带了 report_context，就直接用 report 专属路径（高性能云端直连）
        if (ctx.report_context) {
          pendingReportContext.value = ctx.report_context
          pendingHighPerformance.value = ctx.high_performance ?? userStore.highPerformance
          await nextTick()
          handleSend({
            displayText,
            actualQuestion: ctx.actualQuestion || displayText,
            report_context: ctx.report_context,
            high_performance: ctx.high_performance ?? userStore.highPerformance,
          })
        } else {
          // 兼容旧版：完整 prompt 走 qa 路径
          await nextTick()
          handleSend({ displayText, actualQuestion: ctx.prompt })
        }
      }
    } catch {
      /* 格式异常则忽略，不影响普通咨询 */
    }
  }
  // P3-P2：进入页面即拉取主动提醒（服务端按需评估 + 冷却）
  loadProactive()
})
</script>

<style scoped>
/* ================= P9-C 星语顾问台 ================= */
.cs-page {
  font-family: 'Noto Sans SC', -apple-system, 'PingFang SC', 'Microsoft YaHei', sans-serif;
  background:
    radial-gradient(ellipse at 12% 0%, rgba(217, 162, 74, .13), transparent 40%),
    linear-gradient(168deg, #1C1710, #12100A 60%);
  border-radius: 18px;
  color: #F0E2C4;
  overflow: hidden;
  display: flex;
  flex-direction: column;
  min-height: 620px;
}
.cs-page button { font-family: inherit; cursor: pointer; }

@keyframes csRise {
  from { opacity: 0; transform: translateY(14px); }
  to { opacity: 1; transform: none; }
}

/* ===== 星轨头像带 ===== */
.cs-band {
  display: flex; align-items: center; gap: 12px;
  padding: 14px 22px;
  border-bottom: 1px solid rgba(217, 162, 74, .2);
  animation: csRise .6s ease backwards;
}
.cs-avatar { position: relative; width: 40px; height: 40px; flex-shrink: 0; }
.cs-avatar .core {
  position: absolute; inset: 6px; border-radius: 50%;
  background: radial-gradient(circle at 34% 30%, #3A2E1B, #1A140C 72%);
  border: 1px solid rgba(232, 185, 115, .6);
  display: flex; align-items: center; justify-content: center;
  color: #E8B973;
  box-shadow: 0 0 18px rgba(217, 162, 74, .4);
  animation: csBreath 3.2s ease-in-out infinite;
}
@keyframes csBreath { 50% { box-shadow: 0 0 26px rgba(217, 162, 74, .62); } }
.cs-avatar .orb {
  position: absolute; inset: -3px; border-radius: 50%;
  border: 1px dashed rgba(217, 162, 74, .35);
  animation: csSpin 14s linear infinite;
}
.cs-avatar .orb::after {
  content: ''; position: absolute; top: -3px; left: 50%;
  width: 5px; height: 5px; border-radius: 50%;
  background: #E8B973; box-shadow: 0 0 8px rgba(232, 185, 115, .9);
}
@keyframes csSpin { to { transform: rotate(360deg); } }
.cs-band .tt b {
  display: block; font-size: 14.5px; font-weight: 900;
  letter-spacing: .1em; color: #F6EAD6;
  font-family: 'Noto Serif SC', serif;
}
.cs-band .tt span {
  display: flex; align-items: center; gap: 5px;
  font-size: 10px; color: #9A8A6C; margin-top: 2px;
}
.cs-band .tt span i {
  width: 6px; height: 6px; border-radius: 50%;
  background: #8FBF7F; box-shadow: 0 0 8px rgba(143, 191, 127, .8);
  animation: csBlink 2.4s ease-in-out infinite;
}
@keyframes csBlink { 50% { opacity: .35; } }
.cs-band .model {
  margin-left: auto; font-size: 10px; letter-spacing: .14em; color: #B9A78A;
  border: 1px solid rgba(217, 162, 74, .3); border-radius: 99px;
  padding: 4px 12px; background: rgba(217, 162, 74, .07);
}

/* ===== 主体两栏 ===== */
.cs-body {
  flex: 1; display: grid; grid-template-columns: 1fr 288px; min-height: 0;
  animation: csRise .7s ease .1s backwards;
}
.cs-chat { display: flex; flex-direction: column; min-width: 0; }
.cs-msgs {
  flex: 1; overflow-y: auto; min-height: 380px; max-height: 560px;
  padding: 20px 24px; display: flex; flex-direction: column; gap: 16px;
}
.msg { display: flex; gap: 11px; max-width: 86%; }
.msg.user { align-self: flex-end; flex-direction: row-reverse; }
.msg.agent-card { width: 86%; }
.mavatar {
  width: 28px; height: 28px; border-radius: 50%; flex-shrink: 0;
  display: flex; align-items: center; justify-content: center;
  background: radial-gradient(circle at 34% 30%, #3A2E1B, #1A140C 72%);
  border: 1px solid rgba(232, 185, 115, .5); color: #E8B973;
}
.msg.user .mavatar {
  background: linear-gradient(135deg, #E8B973, #B36B2A);
  color: #14110B; border: none;
}
.bub {
  border: 1px solid rgba(217, 162, 74, .22);
  background: rgba(217, 162, 74, .05);
  border-radius: 4px 14px 14px 14px;
  padding: 11px 14px; font-size: 12.5px; line-height: 1.95; color: #D8C9A8;
  min-width: 0; overflow-wrap: break-word;
}
.msg.user .bub {
  background: linear-gradient(135deg, #E8B973, #C98F4A);
  color: #14110B; border: none; font-weight: 600;
  border-radius: 14px 4px 14px 14px;
}
.bub b { color: #E8B973; }
.msg.user .bub b { color: #14110B; }
.rec-chip {
  display: inline-block; font-size: 9.5px; color: #8C7A5E;
  border: 1px solid rgba(217, 162, 74, .25); border-radius: 99px;
  padding: 1px 8px; margin-bottom: 7px;
}
.bub-typing { display: flex; align-items: center; padding: 14px 16px; }
.tdots { display: inline-flex; gap: 6px; }
.tdots i {
  width: 7px; height: 7px; border-radius: 50%;
  background: #D9A24A; opacity: .4;
  animation: csType 1.1s ease-in-out infinite;
}
.tdots i:nth-child(2) { animation-delay: .18s; }
.tdots i:nth-child(3) { animation-delay: .36s; }
@keyframes csType { 50% { opacity: 1; transform: translateY(-4px); } }

/* 仪轨结果卡 */
.agent-frame {
  border: 1px solid rgba(217, 162, 74, .3); border-radius: 12px;
  overflow: hidden; background: linear-gradient(170deg, #221B10, #16110A);
}
.agent-frame .ar-h {
  display: flex; align-items: center; gap: 8px;
  padding: 9px 13px; border-bottom: 1px dashed rgba(217, 162, 74, .25);
  font-size: 11.5px; font-weight: 700; color: #E8B973; letter-spacing: .06em;
}
.agent-frame .ar-h svg { color: #E8B973; }
.agent-frame .ar-b { padding: 11px 13px; font-size: 11.5px; line-height: 1.9; color: #C9B896; }

/* ===== P3-P2 主动提醒横幅（暗金主题）===== */
.pa-strip { padding: 8px 22px 0; }
.pa-banner {
  display: flex; align-items: flex-start; gap: 10px;
  padding: 10px 12px; border-radius: 10px;
  border: 1px solid rgba(217, 162, 74, .35);
  background: linear-gradient(135deg, rgba(217, 162, 74, .14), rgba(217, 162, 74, .04));
}
.pa-banner + .pa-banner { margin-top: 8px; }
.pa-banner.warn { border-color: rgba(240, 160, 80, .5); }
/* 操作反馈条：开启/忽略失败。错误态用暖红（与页面暖金主题同族，不引入新色系） */
.pa-hint .pa-banner {
  border-color: rgba(217, 162, 74, .45);
  background: linear-gradient(135deg, rgba(217, 162, 74, .10), rgba(217, 162, 74, .03));
}
.pa-hint.err .pa-banner {
  border-color: rgba(214, 96, 77, .5);
  background: linear-gradient(135deg, rgba(214, 96, 77, .14), rgba(214, 96, 77, .04));
}
.pa-hint .pa-text { font-size: 12.5px; color: rgba(235, 225, 205, .85); }
.pa-hint.err .pa-text { color: #f0b3a8; }
.pa-banner.optin { border-style: dashed; background: rgba(217, 162, 74, .06); }
.pa-ico { color: #d9a24a; flex: none; margin-top: 2px; }
.pa-body { flex: 1; min-width: 0; }
.pa-title { font-size: 12px; color: #d9a24a; letter-spacing: .5px; margin-bottom: 2px; font-weight: 700; }
.pa-text { font-size: 12.5px; color: rgba(235, 225, 205, .92); line-height: 1.55; }
.pa-actions { display: flex; gap: 6px; flex: none; align-items: center; }
.pa-btn {
  padding: 4px 10px; border-radius: 999px;
  font-size: 12px; border: 1px solid rgba(217, 162, 74, .5);
  background: rgba(217, 162, 74, .16); color: #e8c98a;
}
.pa-btn:hover { background: rgba(217, 162, 74, .28); }
.pa-btn.ghost { background: transparent; color: rgba(235, 225, 205, .7); border-color: rgba(235, 225, 205, .25); }
.pa-btn:disabled { opacity: .6; cursor: not-allowed; }

/* 输入区 */
.cs-input {
  display: flex; gap: 10px;
  padding: 14px 22px;
  border-top: 1px solid rgba(217, 162, 74, .18);
  background: rgba(10, 8, 5, .3);
}
.cs-input .fld {
  flex: 1; display: flex; align-items: center; gap: 9px;
  border: 1px solid rgba(217, 162, 74, .35); border-radius: 12px;
  padding: 0 14px; background: rgba(24, 19, 12, .8); transition: .25s;
}
.cs-input .fld:focus-within { border-color: #D9A24A; box-shadow: 0 0 0 3px rgba(217, 162, 74, .12); }
.cs-input .fld svg { color: #8C7A5E; flex-shrink: 0; }
.cs-input input {
  flex: 1; background: none; border: none; outline: none;
  color: #F0E2C4; font-size: 12.5px; padding: 12px 0; font-family: inherit;
}
.cs-input input::placeholder { color: #6E6049; }
.cs-send {
  display: inline-flex; align-items: center; gap: 7px;
  border: none; border-radius: 12px; padding: 0 18px;
  font-size: 12.5px; font-weight: 700; letter-spacing: .06em; color: #14110B;
  background: linear-gradient(135deg, #E8B973, #B36B2A);
  transition: .25s; box-shadow: 0 8px 20px -8px rgba(217, 162, 74, .55);
}
.cs-send:hover { filter: brightness(1.1); }
.cs-send:disabled { opacity: .6; cursor: not-allowed; }

/* ===== P3-P3 多模态：图片 / 语音 ===== */
.cs-multimodal {
  display: flex; align-items: center; gap: 10px; flex-wrap: wrap;
  padding: 10px 22px 0;
}
.cs-img-preview { position: relative; }
.cs-img-preview img {
  max-height: 64px; max-width: 96px; border-radius: 8px;
  border: 1px solid rgba(217, 162, 74, .45); display: block; object-fit: cover;
}
.cs-img-preview .img-x {
  position: absolute; top: -7px; right: -7px; width: 18px; height: 18px;
  border-radius: 50%; border: 1px solid rgba(217, 162, 74, .5);
  background: #1A140C; color: #E8B973; font-size: 12px; line-height: 1;
  cursor: pointer; display: flex; align-items: center; justify-content: center;
}
.mm-hint { font-size: 10.5px; color: #B99B62; }
.tool-btn {
  flex-shrink: 0; width: 42px; align-self: stretch; border-radius: 12px;
  border: 1px solid rgba(217, 162, 74, .35); background: rgba(24, 19, 12, .8);
  color: #D9A24A; display: inline-flex; align-items: center; justify-content: center;
  cursor: pointer; transition: .25s;
}
.tool-btn:hover { border-color: #D9A24A; color: #E8B973; }
.tool-btn:disabled { opacity: .5; cursor: not-allowed; }
.tool-btn.on { border-color: #E8B973; color: #14110B; background: #E8B973; animation: mmPulse 1.2s ease-in-out infinite; }
.hidden-file { display: none; }
.spin { animation: mmSpin .9s linear infinite; }
@keyframes mmSpin { to { transform: rotate(360deg); } }
@keyframes mmPulse { 50% { box-shadow: 0 0 0 4px rgba(217, 162, 74, .18); } }

/* ===== 右栏星轨 ===== */
.cs-rail {
  border-left: 1px solid rgba(217, 162, 74, .14);
  padding: 16px; background: rgba(10, 8, 5, .35);
  overflow-y: auto; max-height: 640px;
}
.rail-h {
  font-size: 10.5px; letter-spacing: .2em; color: #D9A24A;
  margin: 0 0 10px; display: flex; align-items: center; gap: 6px;
}
.rail-h.mt { margin-top: 18px; }
.qstar {
  width: 100%; display: flex; align-items: center; gap: 9px; text-align: left;
  border: 1px solid rgba(217, 162, 74, .22); background: rgba(217, 162, 74, .05);
  color: #C9B896; font-size: 11.5px; padding: 9px 12px;
  border-radius: 11px; margin-bottom: 8px; transition: .25s; line-height: 1.5;
}
.qstar:hover {
  border-color: rgba(232, 185, 115, .6); background: rgba(217, 162, 74, .11);
  color: #F0E2C4; transform: translateX(3px);
}
.qstar:disabled { opacity: .55; cursor: not-allowed; }
.qstar .qn {
  width: 18px; height: 18px; border-radius: 50%;
  border: 1px solid rgba(217, 162, 74, .45);
  display: flex; align-items: center; justify-content: center;
  flex-shrink: 0; font-size: 9px; color: #E8B973;
}
.ag-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; }
.ag {
  border: 1px solid rgba(217, 162, 74, .22); border-radius: 11px;
  background: rgba(217, 162, 74, .05); padding: 10px 8px;
  display: flex; flex-direction: column; align-items: center; gap: 6px;
  color: #C9B896; font-size: 10.5px; transition: .25s; position: relative;
}
.ag:hover {
  border-color: rgba(232, 185, 115, .6); background: rgba(217, 162, 74, .12);
  color: #F0E2C4; transform: translateY(-2px);
}
.ag:disabled { opacity: .6; cursor: not-allowed; }
.ag svg { color: #E8B973; }
.ag .ag-spin { position: absolute; top: 5px; right: 7px; animation: csSpin 1s linear infinite; }

/* 快照 */
.snap {
  border: 1px solid rgba(217, 162, 74, .22); border-radius: 12px;
  padding: 12px; background: rgba(217, 162, 74, .05);
}
.srow {
  display: flex; align-items: center; gap: 9px;
  font-size: 11px; color: #C9B896; padding: 5.5px 0;
}
.srow svg { color: #D9A24A; flex-shrink: 0; }
.srow b { margin-left: auto; color: #F0E2C4; font-weight: 700; text-align: right; }
.sdiv { height: 1px; background: rgba(217, 162, 74, .15); margin: 6px 0; }
.snap .meal { padding: 5px 0 5px 8px; border-left: 2px solid rgba(217, 162, 74, .35); margin-bottom: 4px; }
.snap .meal:last-child { margin-bottom: 0; }
.snap .meal-h { display: flex; align-items: baseline; gap: 8px; font-size: 10.5px; }
.snap .meal-h b { color: #E8B973; font-weight: 700; }
.snap .meal-h span { color: #8C7A5E; font-size: 9.5px; margin-left: auto; }
.snap .meal p { font-size: 10px; color: #A89572; line-height: 1.7; margin: 2px 0 0; }
.snap-empty { font-size: 11px; color: #8C7A5E; text-align: center; padding: 14px 0; }
.rail-note {
  margin-top: 14px; padding: 10px 11px; border-radius: 10px;
  border: 1px dashed rgba(217, 162, 74, .3);
  font-size: 10px; line-height: 1.8; color: #9A8A6C;
}

/* ===== P2 长期记忆面板（D4）===== */
.mem-panel {
  padding: 8px 9px; border-radius: 10px;
  background: rgba(255, 255, 255, .6); border: 1px solid rgba(217, 162, 74, .16);
}
.mem-hint {
  font-size: 9px; line-height: 1.6; color: #A89575;
  padding: 0 0 6px; border-bottom: 1px dashed rgba(217, 162, 74, .12);
  margin-bottom: 2px;
}
.mem-row {
  display: flex; align-items: center; gap: 6px;
  padding: 5px 0; border-bottom: 1px dashed rgba(217, 162, 74, .12);
}
.mem-row:last-of-type { border-bottom: none; }
.mem-tag {
  flex: none; font-size: 9px; padding: 1px 5px; border-radius: 5px;
  background: rgba(217, 162, 74, .14); color: #8A6B2F;
}
.mem-tag.k-constraint, .mem-tag.k-health { background: rgba(200, 80, 80, .12); color: #A33; }
.mem-tag.k-goal { background: rgba(80, 150, 120, .14); color: #2F7A5E; }
.mem-txt { flex: 1; font-size: 11px; color: #5C4B32; line-height: 1.5; word-break: break-all; }
.mem-del {
  flex: none; border: none; background: none; cursor: pointer;
  color: #B9A88A; padding: 2px; border-radius: 4px;
}
.mem-del:hover { color: #B44; background: rgba(200, 80, 80, .08); }
.mem-empty { font-size: 10px; color: #A89575; padding: 4px 0 8px; line-height: 1.6; }
.mem-add { display: flex; gap: 4px; margin-top: 8px; }
.mem-kind {
  flex: none; font-size: 10px; padding: 3px 4px; border-radius: 6px;
  border: 1px solid rgba(217, 162, 74, .25); background: #fff; color: #6B5940;
}
.mem-input {
  flex: 1; min-width: 0; font-size: 10px; padding: 4px 6px; border-radius: 6px;
  border: 1px solid rgba(217, 162, 74, .25); background: #fff; color: #5C4B32;
}
.mem-input:focus { outline: none; border-color: rgba(217, 162, 74, .5); }
.mem-btn {
  flex: none; display: flex; align-items: center; justify-content: center;
  width: 22px; border: none; border-radius: 6px; cursor: pointer;
  background: rgba(217, 162, 74, .85); color: #fff;
}
.mem-btn:disabled { opacity: .4; cursor: not-allowed; }
/* ===== P1 待确认候选 ===== */
.mem-pending {
  margin-bottom: 8px; padding-bottom: 6px;
  border-bottom: 1px solid rgba(217, 162, 74, .18);
}
.mem-pending-h {
  display: flex; align-items: center; gap: 5px;
  font-size: 10px; font-weight: 600; color: #8A6B2F; padding: 2px 0 4px;
}
.mem-pending-h span {
  font-size: 9px; padding: 0 4px; border-radius: 6px;
  background: rgba(217, 162, 74, .16);
}
.mem-row.pending { flex-wrap: wrap; }
.mem-origin {
  margin-left: 4px; font-style: normal; font-size: 9px; color: #A89575;
}
.mem-basis {
  display: block; margin-top: 2px; font-style: normal; font-size: 9px;
  color: #A89575; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
}
.mem-mini {
  flex: none; font-size: 9px; padding: 2px 6px; border-radius: 5px;
  border: 1px solid rgba(217, 162, 74, .28); background: #fff;
  color: #8A6B2F; cursor: pointer;
}
.mem-mini.primary { background: rgba(217, 162, 74, .85); border-color: transparent; color: #fff; }
.mem-mini:disabled { opacity: .45; cursor: not-allowed; }

/* ===== 07 §5 多分支：对话回溯面板 ===== */
.trace-panel {
  padding: 8px 9px; border-radius: 10px;
  background: rgba(255, 255, 255, .6); border: 1px solid rgba(217, 162, 74, .16);
  max-height: 220px; overflow-y: auto;
}
.trace-row {
  display: flex; align-items: center; gap: 6px;
  padding: 6px 7px; border-radius: 8px; cursor: pointer;
  border-bottom: 1px dashed rgba(217, 162, 74, .12);
  transition: background .2s;
}
.trace-row:last-child { border-bottom: none; }
.trace-row:hover { background: rgba(217, 162, 74, .12); }
.trace-seq {
  flex: none; font-size: 10.5px; font-weight: 700; color: #B36B2A;
  background: rgba(217, 162, 74, .16); border-radius: 5px; padding: 1px 6px;
}
.trace-cap {
  flex: none; font-size: 9px; padding: 1px 5px; border-radius: 5px;
  background: rgba(80, 150, 120, .16); color: #2F7A5E;
}
.trace-text {
  flex: 1; min-width: 0; font-size: 11px; color: #5C4B32; line-height: 1.5;
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
}
.trace-quote {
  flex: none; font-size: 10px; color: #B36B2A; opacity: 0; transition: opacity .2s;
  border: 1px solid rgba(217, 162, 74, .4); border-radius: 6px; padding: 1px 7px;
}
.trace-row:hover .trace-quote { opacity: 1; }


/* 报告徽章 */
.welcome-badge {
  display: inline-flex; align-self: flex-start; align-items: center; gap: 6px;
  padding: 6px 12px;
  border-radius: 16px;
  background: linear-gradient(135deg, rgba(217, 162, 74, .16), rgba(217, 162, 74, .06));
  border: 1px solid rgba(217, 162, 74, .35);
  color: #E8B973;
  font-size: 11px; font-weight: 600;
  animation: csRise .4s cubic-bezier(.22, 1, .36, 1);
}

/* ===== Markdown 暗金主题 ===== */
.markdown-body {
  font-size: 12.5px; line-height: 1.9; color: #D8C9A8;
  word-break: break-word;
}
.markdown-body > *:first-child { margin-top: 0; }
.markdown-body > *:last-child { margin-bottom: 0; }
.markdown-body h1, .markdown-body h2, .markdown-body h3, .markdown-body h4 {
  font-weight: 700; margin: 14px 0 8px; line-height: 1.3;
  color: #E8B973; font-family: 'Noto Serif SC', serif;
}
.markdown-body h1 { font-size: 17px; }
.markdown-body h2 { font-size: 15px; border-bottom: 1px solid rgba(217, 162, 74, .2); padding-bottom: 4px; }
.markdown-body h3 { font-size: 14px; }
.markdown-body h4 { font-size: 13px; }
.markdown-body p { margin: 6px 0; }
.markdown-body ul, .markdown-body ol { padding-left: 20px; margin: 6px 0; }
.markdown-body ul li { list-style: disc; }
.markdown-body ol li { list-style: decimal; }
.markdown-body li { margin: 2px 0; }
.markdown-body strong { font-weight: 700; color: #E8B973; }
.markdown-body em { font-style: italic; opacity: .92; }
.markdown-body table {
  width: 100%; border-collapse: collapse; margin: 10px 0;
  font-size: 11.5px; display: block; overflow-x: auto;
}
.markdown-body table th, .markdown-body table td {
  border: 1px solid rgba(217, 162, 74, .25);
  padding: 6px 8px; text-align: left; vertical-align: top;
}
.markdown-body table th {
  background: rgba(217, 162, 74, .1); font-weight: 700;
  color: #E8B973; white-space: nowrap;
}
.markdown-body table tr:nth-child(even) td { background: rgba(217, 162, 74, .04); }
.markdown-body blockquote {
  border-left: 3px solid #D9A24A; padding: 4px 10px; margin: 8px 0;
  background: rgba(217, 162, 74, .07); color: #C9B896; font-size: 12px;
}
.markdown-body code {
  background: rgba(217, 162, 74, .12); padding: 1px 4px; border-radius: 4px;
  font-size: 11px; font-family: Menlo, Consolas, monospace; color: #E8B973;
}
.markdown-body hr { border: none; border-top: 1px dashed rgba(217, 162, 74, .3); margin: 10px 0; }
.markdown-body a { color: #E8B973; }

/* ===== 反馈条（数据飞轮入口） ===== */
.fb-bar {
  display: flex; align-items: center; gap: 6px;
  margin-top: 10px; padding-top: 8px;
  border-top: 1px dashed rgba(217, 162, 74, .18);
  flex-wrap: wrap;
}
/* P3-P1 任务卡：多轮任务的状态 / 进度 / 日程 */
.task-card {
  margin-top: 10px; border: 1px solid rgba(217, 162, 74, .3); border-radius: 12px;
  background: linear-gradient(170deg, #221B10, #16110A);
  padding: 10px 12px; font-size: 11.5px; color: #D8C9A8;
}
.task-card .tc-h { display: flex; align-items: center; gap: 7px; color: #E8B973; font-weight: 700; letter-spacing: .04em; }
.task-card .tc-title { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.task-card .tc-status {
  font-size: 10px; font-weight: 500; padding: 1px 8px; border-radius: 99px;
  border: 1px solid rgba(217, 162, 74, .4); color: #E8B973; flex-shrink: 0;
}
.task-card .tc-status.cancelled { border-color: rgba(140, 122, 94, .5); color: #8C7A5E; }
.task-card .tc-status.completed { border-color: rgba(126, 196, 131, .5); color: #9BD3A0; }
.task-card .tc-progress { display: flex; align-items: center; gap: 8px; margin: 8px 0 6px; }
.task-card .tc-bar { flex: 1; height: 4px; border-radius: 99px; background: rgba(217, 162, 74, .15); overflow: hidden; }
.task-card .tc-bar i { display: block; height: 100%; border-radius: 99px; background: #D9A24A; transition: width .3s ease; }
.task-card .tc-num { font-size: 10px; color: #8C7A5E; white-space: nowrap; }
.task-card .tc-items { list-style: none; margin: 0; padding: 0; display: grid; grid-template-columns: 1fr 1fr; gap: 4px 10px; }
.task-card .tc-items li { display: flex; gap: 6px; min-width: 0; }
.task-card .tc-items b { color: #E8B973; font-weight: 600; flex-shrink: 0; }
.task-card .tc-items span { color: #D8C9A8; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.task-card .tc-items span.empty { color: #8C7A5E; font-style: italic; }

/* F-6 写回提议卡：与任务卡同一视觉语言（深色 + 琥珀描边），确认后置成功色 */
.wp-card {
  margin-top: 10px; border: 1px solid rgba(217, 162, 74, .3); border-radius: 12px;
  background: linear-gradient(170deg, #221B10, #16110A);
  padding: 10px 12px; font-size: 11.5px; color: #D8C9A8;
}
.wp-card.done { border-color: rgba(126, 196, 131, .45); }
.wp-card.dismissed { opacity: .55; }
.wp-card.failed { border-color: rgba(214, 106, 94, .5); }
.wp-card.blocked { border-color: rgba(214, 106, 94, .45); }
.wp-card .wp-h { display: flex; align-items: center; gap: 7px; color: #E8B973; font-weight: 700; letter-spacing: .04em; }
.wp-card .wp-title { flex: 1; min-width: 0; }
.wp-card .wp-state { font-size: 10px; font-weight: 500; padding: 1px 8px; border-radius: 99px; border: 1px solid rgba(140, 122, 94, .5); color: #8C7A5E; }
.wp-card .wp-state.done { border-color: rgba(126, 196, 131, .5); color: #9BD3A0; }
.wp-card .wp-body { margin: 8px 0 2px; color: #EFE3C8; font-size: 12.5px; }
.wp-card .wp-impact { margin-top: 5px; font-size: 10.5px; line-height: 1.55; color: #9C8C6E; }
.wp-card .wp-candidates { margin-top: 7px; display: flex; flex-wrap: wrap; gap: 6px; }
.wp-card .wp-cand-hint { flex-basis: 100%; font-size: 10.5px; color: #C9B283; }
.wp-card .wp-cand {
  display: inline-flex; align-items: baseline; gap: 6px;
  padding: 3px 10px; border-radius: 8px; font-size: 11px; cursor: pointer;
  border: 1px solid rgba(217, 162, 74, .4); background: rgba(217, 162, 74, .08); color: #F2D8A8;
}
.wp-card .wp-cand:hover:not(:disabled) { border-color: #D9A24A; background: rgba(217, 162, 74, .16); }
.wp-card .wp-cand.selected { border-color: #D9A24A; background: rgba(217, 162, 74, .22); font-weight: 600; }
.wp-card .wp-cand:disabled { opacity: .5; cursor: not-allowed; }
.wp-card .wp-cand-cal { font-size: 9.5px; color: #9C8C6E; }
.wp-card .wp-item { padding: 6px 0; border-top: 1px dashed rgba(217, 162, 74, .16); }
.wp-card .wp-item:first-child { border-top: none; padding-top: 4px; }
.wp-card .wp-item-line { display: flex; align-items: baseline; gap: 7px; flex-wrap: wrap; }
.wp-card .wp-item-idx {
  min-width: 15px; height: 15px; border-radius: 5px; font-size: 9.5px;
  display: inline-flex; align-items: center; justify-content: center;
  background: rgba(217, 162, 74, .14); color: #C9B283;
}
.wp-card .wp-item-name { color: #EFE3C8; font-weight: 600; }
.wp-card .wp-item-w { color: #F2D8A8; font-size: 11px; }
.wp-card .wp-item-w.estimated { color: #E8B973; }
.wp-card .wp-item-basis { margin: 3px 0 0 22px; font-size: 9.5px; color: #9C8C6E; }
.wp-card .wp-item-edit {
  margin: 5px 0 0 22px; display: flex; align-items: center; gap: 6px;
  font-size: 10.5px; color: #C9B283;
}
.wp-card .wp-item-edit input {
  width: 64px; padding: 2px 6px; border-radius: 6px; font-size: 11px;
  border: 1px solid rgba(217, 162, 74, .4); background: rgba(0, 0, 0, .18);
  color: #F2D8A8;
}
.wp-card .wp-item-src { font-size: 9.5px; color: #9C8C6E; }
.wp-card .wp-item-src.user { color: #9BD3A0; }
.wp-card .wp-variants { margin: 5px 0 0 22px; display: flex; flex-wrap: wrap; gap: 6px; align-items: center; }
.wp-card .wp-variants-hint { font-size: 10px; color: #C9B283; }
.wp-card .wp-item-match { font-size: 9.5px; color: #9C8C6E; }
.wp-card .wp-item-match.not_found { color: #E0857A; }
.wp-card .wp-item-match.candidates { color: #E8B973; }
.wp-card .wp-item-matched { font-size: 10px; color: #9BD3A0; }
.wp-card .wp-error { margin-top: 6px; font-size: 10.5px; color: #E0857A; }
.wp-card .wp-state.failed { border-color: rgba(214, 106, 94, .55); color: #E0857A; }
.wp-card .wp-actions { display: flex; gap: 8px; margin-top: 9px; }
.wp-card .wp-btn {
  padding: 4px 12px; border-radius: 8px; font-size: 11px; cursor: pointer;
  border: 1px solid rgba(217, 162, 74, .4); background: transparent; color: #D8C9A8;
  transition: background .2s, border-color .2s;
}
.wp-card .wp-btn:hover:not(:disabled) { border-color: #D9A24A; background: rgba(217, 162, 74, .1); }
.wp-card .wp-btn.primary { background: rgba(217, 162, 74, .18); border-color: #D9A24A; color: #F2D8A8; font-weight: 600; }
.wp-card .wp-btn:disabled { opacity: .5; cursor: not-allowed; }
/* docs/209：记录后的实算营养、改份量/换食物、删除 */
.wp-card .wp-result { margin-top: 9px; padding: 8px 10px; border-radius: 9px; background: rgba(126, 196, 131, .07); border: 1px solid rgba(126, 196, 131, .22); }
.wp-card .wp-result-h { font-size: 10.5px; color: #9BD3A0; font-weight: 600; letter-spacing: .03em; }
.wp-card .wp-result-grid { display: flex; flex-wrap: wrap; gap: 4px 14px; margin-top: 5px; font-size: 11px; color: #C9B283; }
.wp-card .wp-result-grid b { color: #F2D8A8; font-size: 12.5px; }
.wp-card .wp-result-meta { display: flex; flex-wrap: wrap; gap: 4px 12px; margin-top: 5px; font-size: 10px; color: #9C8C6E; }
.wp-card .wp-result-meta .ok { color: #9BD3A0; }
.wp-card .wp-result-meta .warn { color: #E8B973; }
.wp-card .wp-result-meta .ver { color: #8C9C9F; }
.wp-card .wp-deleted { margin-top: 8px; font-size: 11px; color: #9BD3A0; }
.wp-card .wp-note { margin-top: 8px; font-size: 10.5px; line-height: 1.55; color: #C9B283; }
.wp-card .wp-edit { margin-top: 9px; padding-top: 8px; border-top: 1px dashed rgba(217, 162, 74, .2); }
.wp-card .wp-edit-row { display: flex; align-items: center; flex-wrap: wrap; gap: 6px 8px; padding: 5px 0; }
.wp-card .wp-edit-food { display: inline-flex; align-items: center; gap: 6px; min-width: 120px; color: #EFE3C8; font-size: 12px; }
.wp-card .wp-edit-weight { display: inline-flex; align-items: center; gap: 3px; font-size: 11px; color: #9C8C6E; }
.wp-card .wp-edit-weight input {
  width: 68px; padding: 3px 6px; border-radius: 6px; font-size: 11px;
  border: 1px solid rgba(217, 162, 74, .35); background: rgba(20, 18, 14, .5); color: #F2D8A8;
}
.wp-card .wp-mini {
  padding: 2px 7px; border-radius: 6px; font-size: 10px; cursor: pointer;
  border: 1px solid rgba(217, 162, 74, .35); background: transparent; color: #C9B283;
}
.wp-card .wp-mini.danger { border-color: rgba(214, 106, 94, .45); color: #E0857A; }
.wp-card .wp-mini:disabled { opacity: .5; cursor: not-allowed; }
.wp-card .wp-edit-search { flex-basis: 100%; display: flex; flex-wrap: wrap; gap: 6px; margin-top: 4px; }
.wp-card .wp-edit-search > input {
  flex: 1; min-width: 130px; padding: 3px 8px; border-radius: 6px; font-size: 11px;
  border: 1px solid rgba(217, 162, 74, .35); background: rgba(20, 18, 14, .5); color: #EFE3C8;
}
.wp-card .wp-edit-results { flex-basis: 100%; display: flex; flex-wrap: wrap; gap: 5px; }
.wp-card .wp-edit-results button {
  padding: 2px 8px; border-radius: 6px; font-size: 10.5px; cursor: pointer;
  border: 1px solid rgba(126, 196, 131, .35); background: rgba(126, 196, 131, .08); color: #BFE5C3;
}
.wp-card .wp-edit-err { margin-top: 6px; font-size: 10.5px; color: #E0857A; }
.wp-card .wp-btn.danger { border-color: rgba(214, 106, 94, .5); color: #E0857A; }
.task-card .tc-foot { margin-top: 7px; padding-top: 6px; border-top: 1px dashed rgba(217, 162, 74, .18); font-size: 10px; color: #8C7A5E; }
.fb-btn {
  width: 26px; height: 26px; border-radius: 8px;
  border: 1px solid rgba(217, 162, 74, .25);
  background: rgba(217, 162, 74, .05);
  color: #9A8A6C;
  display: inline-flex; align-items: center; justify-content: center;
  cursor: pointer; transition: .2s;
}
.fb-btn:hover {
  border-color: rgba(232, 185, 115, .6);
  color: #E8B973; background: rgba(217, 162, 74, .12);
}
.fb-btn.active {
  border-color: #E8B973; color: #E8B973;
  background: rgba(217, 162, 74, .18);
}
.fb-reasons { display: inline-flex; gap: 4px; flex-wrap: wrap; }
.fb-reason {
  font-size: 10.5px; padding: 3px 9px; border-radius: 99px;
  border: 1px solid rgba(217, 162, 74, .3);
  background: rgba(217, 162, 74, .06);
  color: #C9B896; cursor: pointer; transition: .2s;
}
.fb-reason:hover {
  border-color: #E8B973; color: #E8B973;
  background: rgba(217, 162, 74, .14);
}
.fb-done { font-size: 10.5px; color: #8FBF7F; opacity: .8; }

/* ===== 响应式 ===== */
@media (max-width: 1020px) {
  .cs-body { grid-template-columns: 1fr; }
  .cs-rail {
    border-left: none; border-top: 1px solid rgba(217, 162, 74, .14);
    max-height: none;
  }
  .msg, .msg.agent-card { max-width: 96%; }
}
.wp-diet a { color: #3f7a70; font-weight: 600; }

/* ================= A3 个人周报卡 ================= */
.wk-date { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin: 10px 0 4px; font-size: 12px; color: #cbb994; }
.wk-date input { background: rgba(255,255,255,.06); border: 1px solid rgba(215,178,106,.35); color: #F0E2C4; border-radius: 6px; padding: 3px 6px; font-size: 12px; }
.wk-date span { color: #9c8d70; }
.wkr-card { margin-top: 10px; padding: 10px 12px; border-radius: 10px; border: 1px solid rgba(215,178,106,.32); background: rgba(255,255,255,.04); }
.wkr-h { display: flex; align-items: center; gap: 8px; font-size: 13px; color: #e8d8b4; }
.wkr-title { font-weight: 600; }
.wkr-state { margin-left: auto; font-size: 12px; padding: 1px 8px; border-radius: 999px; border: 1px solid currentColor; }
.wkr-state.done { color: #7fc59a; }
.wkr-state.retry { color: #e0a55c; }
.wkr-state.running { color: #86b8dd; }
.wkr-state.unknown { color: #b9a98c; }
.wkr-id { margin-top: 8px; font-size: 11px; color: #9c8d70; word-break: break-all; }
.wkr-line { margin-top: 6px; font-size: 12px; color: #d9c9a6; }
.wkr-bad { color: #e58d84; }
.wkr-actions { display: flex; gap: 10px; margin-top: 10px; }
.wkr-btn { padding: 4px 10px; font-size: 12px; border-radius: 6px; border: 1px solid rgba(215,178,106,.45); background: transparent; color: #e8d8b4; }
.wkr-btn:disabled { opacity: .55; }
.wkr-err { margin-top: 8px; font-size: 12px; color: #e58d84; line-height: 1.6; }
</style>
