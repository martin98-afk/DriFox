"""运行时负责轮次配额和待投递消息的续轮决策。"""

from loguru import logger

from ..contracts.loop_policy import LoopDecision, LoopState


class RuntimeRounds:
    _loop_policy_id = None
    _loop_policy_obj = None
    _loop_round_count = 0

    def _round_config(self):
        return getattr(self, "_llm_config", None) or getattr(self, "llm_config", None) or {}

    def _loop_policy(self):
        """当前生效的循环策略：引擎显式 loop_policy_id > 全局激活策略

        loop_policy_id 由 ConversationConfig 声明（插件自建引擎），按 id 直接从
        registry.policies() 取对象 —— 不调用 set_active，因此不会污染主对话的
        全局激活槽。未设置或 id 不存在时回落 get_active()，零行为变化。
        """
        if self._loop_policy_obj is None:
            from ..registries.loop_policy_registry import LoopPolicyRegistry

            registry = LoopPolicyRegistry.get_instance()
            policy = None
            policy_id = self._loop_policy_id
            if policy_id:
                # 指定 id（如 "minimal"）：按 id 直接定位策略对象
                policy = registry.policies().get(policy_id)
                if policy is None:
                    logger.warning(f"[LoopPolicy] 未找到 id={policy_id!r}，回落全局激活策略")
            self._loop_policy_obj = policy if policy is not None else registry.get_active()
        return self._loop_policy_obj

    def _check_loop_round_limit(self) -> bool:
        """轮数上限检查（返回 True=超限应结束）。默认策略 None=不限，零行为变化。

        异常安全：策略 max_rounds 拖异常时回退 None（不限），与 _adapter_flags 防御风格一致。
        """
        self._loop_round_count = getattr(self, "_loop_round_count", 0) + 1
        try:
            max_rounds = self._loop_policy().max_rounds(self._round_config())
        except Exception as exc:
            logger.warning(f"[LoopPolicy] max_rounds 调用异常，回退默认（不限）: {exc!r}")
            max_rounds = None
        if max_rounds is not None and self._loop_round_count > max_rounds:
            logger.warning(f"[LoopPolicy] 达到最大轮数 {max_rounds}（{self._loop_policy().id}），主动结束本轮对话")
            return True
        return False

    def _drain_pending_hooks_before_exit(self, client, messages):
        """先检查配额和策略，拒绝续轮时保留队列，避免产生无人回答的消息。"""
        backend = getattr(self.tool_resources, "_backend", None)
        queue = getattr(backend, "_hook_message_queue", None)
        if queue is None or queue.empty():
            return False
        if getattr(self, "_is_cancelled", False):
            client._reclaim_pending_interjects_on_exit()
            return False
        if not client._has_consumable_hook_messages(queue):
            return False
        try:
            limit = self._loop_policy().max_rounds(self._round_config())
        except Exception as exc:
            logger.warning(f"[LoopPolicy] 续轮配额检查异常: {exc!r}")
            limit = None
        if limit is not None and self._loop_round_count >= limit:
            client._defer_unread_mail()
            return False
        try:
            decision = self._loop_policy().should_continue(
                LoopState(round_count=self._loop_round_count, stop_hook_injected=True)
            )
        except Exception as exc:
            logger.warning(f"[LoopPolicy] 续轮判断异常: {exc!r}")
            decision = LoopDecision.CONTINUE
        if decision is not LoopDecision.CONTINUE:
            client._defer_unread_mail()
            if getattr(client, "_yield_to_interjection", False) is True and client._has_pending_interject():
                # 同一个未消费的插话会再次令模型让出请求，不能无限循环。
                raise RuntimeError("当前循环策略已停止续轮，插话未被消费")
            return False
        client._inject_pending_hook_messages(session_messages_target=messages, include_team_mail=True)
        self._emit_with_callback("finished_with_messages", self.finished_with_messages, list(messages))
        return True
