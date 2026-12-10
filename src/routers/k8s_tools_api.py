"""
Kubernetes Tools REST API Router.

This module exposes Kubernetes agent tools as REST API endpoints by wrapping
the tools defined in src/agents/k8s/tools.
All endpoints require Kubernetes authentication headers.
"""

from http import HTTPStatus
from typing import Annotated

from fastapi import APIRouter, Body, Depends, HTTPException, Response

from agents.k8s.tools.logs import fetch_pod_logs_tool
from agents.k8s.tools.query import k8s_overview_query_tool, k8s_query_tool
from routers.common import (
    API_PREFIX,
    K8sOverviewRequest,
    K8sOverviewResponse,
    K8sQueryRequest,
    K8sQueryResponse,
    PodLogsRequest,
    PodLogsResponse,
    init_k8s_client,
)
from services.k8s import IK8sClient
from services.k8s_models import PodLogsResult
from utils.exceptions import K8sClientError, NoLogsAvailableError, public_error_message
from utils.logging import get_logger

logger = get_logger(__name__)


# ============================================================================
# Router
# ============================================================================

router = APIRouter(
    prefix=f"{API_PREFIX}/tools/k8s",
    tags=["k8s-tools"],
)


# ============================================================================
# Endpoints
# ============================================================================


@router.post("/query", response_model=K8sQueryResponse)
async def query_k8s_resource(
    request: Annotated[K8sQueryRequest, Body()],
    k8s_client: Annotated[IK8sClient, Depends(init_k8s_client)],
) -> K8sQueryResponse:
    """
    Query Kubernetes resources using the Kubernetes API.
    """
    logger.info("K8s query request")

    try:
        # Use k8s_query_tool from agents/k8s/tools/query.py
        result = await k8s_query_tool.ainvoke({"uri": request.uri, "k8s_client": k8s_client})
        logger.info("K8s query completed successfully")
        return K8sQueryResponse(data=result)
    except K8sClientError as e:
        logger.error("K8s query failed with status %s", e.status_code)
        raise HTTPException(
            status_code=e.status_code,
            detail=e.public_message,
        ) from e
    except Exception as e:
        logger.error("K8s query failed (%s)", type(e).__name__)
        raise HTTPException(
            status_code=HTTPStatus.INTERNAL_SERVER_ERROR,
            detail="K8s query failed",
        ) from e


@router.post("/pods/logs", response_model=PodLogsResponse, response_model_exclude_none=True)
async def get_pod_logs(
    request: Annotated[PodLogsRequest, Body()],
    k8s_client: Annotated[IK8sClient, Depends(init_k8s_client)],
    response: Response,
) -> PodLogsResponse:
    """
    Fetch logs from a Kubernetes pod container.
    """
    logger.info("Pod logs request")

    try:
        result = await fetch_pod_logs_tool.ainvoke(
            {
                "name": request.name,
                "namespace": request.namespace,
                "container_name": request.container_name,
                "k8s_client": k8s_client,
            }
        )

        logger.info("Successfully fetched pod logs")

        # Tool returns dict (serialized Pydantic model), reconstruct for response
        pod_logs_result = PodLogsResult.model_validate(result)

        # Forward the status code from K8s API (e.g., 400 for invalid container)
        response.status_code = pod_logs_result.status_code

    except NoLogsAvailableError as e:
        logger.warning("No pod logs or diagnostic information available")
        raise HTTPException(
            status_code=HTTPStatus.NOT_FOUND,
            detail=public_error_message(e),
        ) from e
    except K8sClientError as e:
        logger.error("Pod logs request failed with status %s", e.status_code)
        raise HTTPException(
            status_code=e.status_code,
            detail=e.public_message,
        ) from e
    except Exception as e:
        logger.error("Pod logs request failed (%s)", type(e).__name__)
        raise HTTPException(
            status_code=HTTPStatus.INTERNAL_SERVER_ERROR,
            detail="Failed to fetch pod logs",
        ) from e

    return PodLogsResponse(
        logs=pod_logs_result.logs,
        diagnostic_context=pod_logs_result.diagnostic_context,
        pod_name=request.name,
        container_name=request.container_name,
    )


@router.post("/overview", response_model=K8sOverviewResponse)
async def get_k8s_overview(
    request: Annotated[K8sOverviewRequest, Body()],
    k8s_client: Annotated[IK8sClient, Depends(init_k8s_client)],
) -> K8sOverviewResponse:
    """
    Get an overview of the Kubernetes cluster or namespace.
    """
    logger.info("K8s overview request")

    try:
        # Use k8s_overview_query_tool from agents/k8s/tools/query.py
        context = await k8s_overview_query_tool.ainvoke(
            {
                "namespace": request.namespace,
                "resource_kind": request.resource_kind,
                "k8s_client": k8s_client,
            }
        )

        logger.info("Successfully retrieved K8s overview")

        return K8sOverviewResponse(context=context)
    except K8sClientError as e:
        logger.error("K8s overview request failed with status %s", e.status_code)
        raise HTTPException(
            status_code=e.status_code,
            detail=e.public_message,
        ) from e
    except Exception as e:
        logger.error("K8s overview request failed (%s)", type(e).__name__)
        raise HTTPException(
            status_code=HTTPStatus.INTERNAL_SERVER_ERROR,
            detail="Failed to get K8s overview",
        ) from e
