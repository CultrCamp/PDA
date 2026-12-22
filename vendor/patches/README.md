# Vendor Patch 관리 절차

`vendor/langcore-live2d-studio`는 공식 upstream 저장소의 고정 커밋(`e49a900f0228a9ec037971507f83081e20839aca`)을 가리키는 git submodule이며, 원본 파일은 직접 수정하지 않습니다.

## 현재 적용 중인 패치

- 없음 (`0`개). 현재 Phase 1 구현은 `banana-live2d-player@0.8.0` 공개 SDK와 `packages/live2d-adapter` 파사드만으로 동작합니다.

## 향후 패치 추가 규칙

1. `vendor/langcore-live2d-studio`를 직접 수정해 커밋하지 않고, `git -C vendor/langcore-live2d-studio diff > ../../vendor/patches/0001-<slug>.patch` 형태로 순번 패치를 생성합니다.
2. 각 패치 상단에 목적, 대상 upstream 커밋 SHA, AGPL-3.0 변경 날짜·사유 고지를 기록합니다.
3. 패치 적용 가능성은 `git -C vendor/langcore-live2d-studio apply --check ../../vendor/patches/*.patch`로 검증합니다.
4. Upstream에 동일 수정이 반영되어 submodule 커밋을 올릴 때 해당 패치를 제거합니다.
