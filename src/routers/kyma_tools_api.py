"""
Kyma Tools REST API Router.

This module exposes Kyma agent tools as REST API endpoints by wrapping
the tools defined in src/agents/kyma/tools.
"""

from http import HTTPStatus
from typing import Annotated

from fastapi import APIRouter, Body, Depends, HTTPException

from agents.kyma.tools.query import (
    fetch_kyma_resource_version,
    kyma_query_tool,
)
from agents.kyma.tools.search import SearchKymaDocTool
from routers.common import (
    API_PREFIX,
    KymaQueryRequest,
    KymaQueryResponse,
    KymaResourceVersionRequest,
    KymaResourceVersionResponse,
    SearchKymaDocRequest,
    SearchKymaDocResponse,
    init_k8s_client,
    init_search_tool,
)
from services.k8s import IK8sClient
from utils.exceptions import K8sClientError
from utils.logging import get_logger

logger = get_logger(__name__)


# ============================================================================
# Router
# ============================================================================

router = APIRouter(
    prefix=f"{API_PREFIX}/tools/kyma",
    tags=["kyma-tools"],
)


# ============================================================================
# Endpoints
# ============================================================================


@router.post("/query", response_model=KymaQueryResponse)
async def query_kyma_resource(
    request: Annotated[KymaQueryRequest, Body()],
    k8s_client: Annotated[IK8sClient, Depends(init_k8s_client)],
) -> KymaQueryResponse:
    """
    Query Kyma resources using the Kubernetes API.
    """
    logger.info("Kyma query request")

    try:
        result = await kyma_query_tool.ainvoke({"uri": request.uri, "k8s_client": k8s_client})
        logger.info("Kyma query completed successfully")
        return KymaQueryResponse(data=result)
    except K8sClientError as e:
        logger.error("Kyma query failed with status %s", e.status_code)
        raise HTTPException(
            status_code=e.status_code,
            detail={
                "error": "Kyma query failed:",
                "message": e.public_message,
            },
        ) from e
    except Exception as e:
        logger.error("Kyma query failed (%s)", type(e).__name__)
        raise HTTPException(
            status_code=HTTPStatus.INTERNAL_SERVER_ERROR,
            detail="Kyma query failed.",
        ) from e


@router.post("/resource-version", response_model=KymaResourceVersionResponse)
async def get_resource_version(
    request: Annotated[KymaResourceVersionRequest, Body()],
    k8s_client: Annotated[IK8sClient, Depends(init_k8s_client)],
) -> KymaResourceVersionResponse:
    """
    Fetch the API version for a Kyma resource kind.
    """
    logger.info("Resource version request")

    try:
        result = fetch_kyma_resource_version.invoke(
            {
                "resource_kind": request.resource_kind,
                "k8s_client": k8s_client,
            }
        )
        # The tool may return "version\nWARNING: ..." for deprecated versions.
        # Split into clean api_version and optional deprecation_warning.
        parts = result.split("\nWARNING: ", maxsplit=1)
        api_version = parts[0]
        deprecation_warning = parts[1] if len(parts) > 1 else None
        logger.info("Resource version lookup successful")
        return KymaResourceVersionResponse(
            resource_kind=request.resource_kind,
            api_version=api_version,
            deprecation_warning=deprecation_warning,
        )
    except K8sClientError as e:
        logger.error("Resource version lookup failed with status %s", e.status_code)
        raise HTTPException(
            status_code=e.status_code,
            detail=e.public_message,
        ) from e
    except Exception as e:
        logger.error("Resource version lookup failed (%s)", type(e).__name__)
        raise HTTPException(
            status_code=HTTPStatus.INTERNAL_SERVER_ERROR,
            detail="Failed to fetch resource version.",
        ) from e


@router.post("/search", response_model=SearchKymaDocResponse)
async def search_kyma_documentation(
    request: Annotated[SearchKymaDocRequest, Body()],
    search_tool: Annotated[SearchKymaDocTool, Depends(init_search_tool)],
) -> SearchKymaDocResponse:
    """
    Search Kyma documentation using semantic search.
    """
    logger.info("Documentation search request")

    try:
        results = await search_tool.arun_list(query=request.query, top_k=request.top_k)
        logger.info(f"Search completed successfully, returned {len(results)} documents")
        return SearchKymaDocResponse(
            results=results,
            query=request.query,
        )
    except Exception as e:
        logger.error("Documentation search failed (%s)", type(e).__name__)
        raise HTTPException(
            status_code=HTTPStatus.INTERNAL_SERVER_ERROR,
            detail="Documentation search failed.",
        ) from e
