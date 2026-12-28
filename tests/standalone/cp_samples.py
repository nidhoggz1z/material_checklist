def sample(**overrides):
    return {
        "taskId": " T-1 ", "bsnEvtId": " B-1 ", "userNo": " U-1 ",
        "aspdNm": " 示例产品 ", "prcsStage": "放款",
        "replyImageUrl": "资料/示例.pdf",
        **overrides,
    }
